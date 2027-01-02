"""Loopback TCP bridge. No UDP, system DNS fallback, service or global settings."""
import asyncio,ipaddress,json,struct,time
from urllib.parse import urlencode
from tls_trust import trusted_context

TIMEOUT=10
IDLE_LIMIT=300
UPSTREAM_PORT=1080


def public_ip(value):
 address=ipaddress.ip_address(value)
 if not address.is_global:raise ValueError('Only public destinations are allowed')
 return str(address)


def parse_target(target):
 if any(ord(c)<33 for c in target) or '@' in target:raise ValueError('Invalid CONNECT target')
 host,port=target.rsplit(':',1);port=int(port)
 if not host or not 1<=port<=65535:raise ValueError('Invalid destination')
 return host.strip('[]'),port


async def read_exact(reader,count):return await asyncio.wait_for(reader.readexactly(count),TIMEOUT)


async def socks_connect(reader,writer,ip,port):
 writer.write(b'\x05\x01\x00');await writer.drain()
 if await read_exact(reader,2)!=b'\x05\x00':raise OSError('Upstream SOCKS authentication rejected')
 address=ipaddress.ip_address(ip)
 writer.write(b'\x05\x01\x00'+(b'\x01' if address.version==4 else b'\x04')+address.packed+struct.pack('!H',port));await writer.drain()
 response=await read_exact(reader,4)
 if response[:3]!=b'\x05\x00\x00':raise OSError('Upstream SOCKS CONNECT failed')
 kind=response[3]
 length=4 if kind==1 else 16 if kind==4 else (await read_exact(reader,1))[0] if kind==3 else 0
 if not length:raise OSError('Invalid upstream SOCKS address')
 await read_exact(reader,length+2)


class Resolver:
 def __init__(self,now=time.monotonic,upstream_port=None):
  self.now=now;self.cache={};self.limit=asyncio.Semaphore(8);self.upstream_port=upstream_port
 async def query(self,host):
  writer=None
  async with self.limit:
   try:
    async with asyncio.timeout(20):
     reader,writer=await asyncio.open_connection('127.0.0.1',self.upstream_port or UPSTREAM_PORT,limit=65536)
     await socks_connect(reader,writer,'1.1.1.1',443)
     await writer.start_tls(trusted_context(),server_hostname='cloudflare-dns.com',ssl_handshake_timeout=10)
     path='/dns-query?'+urlencode({'name':host,'type':'A'})
     writer.write(('GET '+path+' HTTP/1.1\r\nHost: cloudflare-dns.com\r\nAccept: application/dns-json\r\nConnection: close\r\n\r\n').encode('ascii'))
     await writer.drain()
     headers=await reader.readuntil(b'\r\n\r\n')
     if len(headers)>16384 or headers.split(b' ',2)[1]!=b'200':raise OSError('DoH HTTP status or header limit')
     fields={}
     for line in headers.split(b'\r\n')[1:]:
      if b':' in line:
       key,value=line.split(b':',1);fields[key.lower()]=value.strip().lower()
     body=bytearray()
     if fields.get(b'transfer-encoding')==b'chunked':
      while True:
       line=await reader.readline()
       if len(line)>128:raise OSError('DoH chunk header limit')
       size=int(line.split(b';')[0],16)
       if size==0:break
       if size<0 or len(body)+size>65536:raise OSError('DoH response too large')
       body.extend(await reader.readexactly(size))
       if await reader.readexactly(2)!=b'\r\n':raise OSError('DoH chunk format')
     elif b'content-length' in fields:
      size=int(fields[b'content-length'])
      if not 0<=size<=65536:raise OSError('DoH response too large')
      body.extend(await reader.readexactly(size))
     else:
      while True:
       part=await reader.read(4096)
       if not part:break
       body.extend(part)
       if len(body)>65536:raise OSError('DoH response too large')
     return json.loads(body)
   finally:
    if writer is not None:writer.close()
 async def resolve(self,host):
  try:ipaddress.ip_address(host)
  except ValueError:pass
  else:return public_ip(host)
  host=host.encode('idna').decode('ascii').lower().rstrip('.')
  if len(host)>253 or not host or any(not(part and len(part)<=63 and all(c.isalnum() or c=='-' for c in part)) for part in host.split('.')):
   raise ValueError('Invalid domain')
  entry=self.cache.get(host)
  if entry and self.now()<entry[1]:return entry[0]
  data=await self.query(host)
  if data.get('Status')!=0:raise OSError('DoH resolution failed; no OS DNS fallback')
  for row in data.get('Answer',[]):
   if row.get('type')==1:
    ip=public_ip(row['data']);ttl=max(0,min(300,int(row.get('TTL',0))))
    if len(self.cache)>=2048:self.cache.clear()
    self.cache[host]=(ip,self.now()+ttl);return ip
  raise OSError('No usable IPv4 DoH answer')


class Bridge:
 def __init__(self,upstream_port=None):
  self.upstream_port=upstream_port;self.resolver=Resolver(upstream_port=upstream_port)
  self.writers=set();self.tasks=set();self.closing=False;self.active=0
 async def connect(self,host,port):
  ip=await self.resolver.resolve(host)
  reader,writer=await asyncio.wait_for(asyncio.open_connection('127.0.0.1',self.upstream_port or UPSTREAM_PORT),TIMEOUT)
  self.writers.add(writer)
  try:await socks_connect(reader,writer,ip,port)
  except BaseException:writer.close();self.writers.discard(writer);raise
  return reader,writer
 async def relay(self,left_r,left_w,right_r,right_w):
  # One clock for both directions: a long download is silent on the way up, but the connection is in use.
  now=asyncio.get_running_loop().time;active=now()
  async def pump(reader,writer):
   nonlocal active
   while True:
    try:data=await asyncio.wait_for(reader.read(65536),active+IDLE_LIMIT-now())
    except asyncio.TimeoutError:
     if now()<active+IDLE_LIMIT:continue
     raise
    if not data:return
    active=now()
    writer.write(data);await asyncio.wait_for(writer.drain(),TIMEOUT)
  tasks=[asyncio.create_task(pump(left_r,right_w)),asyncio.create_task(pump(right_r,left_w))]
  try:
   done,pending=await asyncio.wait(tasks,return_when=asyncio.FIRST_COMPLETED)
   for task in done:task.result()
  finally:
   for task in tasks:task.cancel()
   await asyncio.gather(*tasks,return_exceptions=True)
 async def handle(self,reader,writer):
  task=asyncio.current_task();self.tasks.add(task);self.writers.add(writer);remote=None
  if self.closing or self.active>=128:
   writer.close();self.tasks.discard(task);self.writers.discard(writer);return
  self.active+=1
  try:
   async with asyncio.timeout(30):
    first=await read_exact(reader,1)
    if first==b'\x05':
     count=(await read_exact(reader,1))[0];methods=await read_exact(reader,count)
     if 0 not in methods:raise ValueError('No supported auth method')
     writer.write(b'\x05\x00');await writer.drain()
     version,cmd,reserved,kind=await read_exact(reader,4)
     if (version,cmd,reserved)!=(5,1,0):raise ValueError('Only TCP CONNECT supported')
     if kind==3:
      size=(await read_exact(reader,1))[0];host=(await read_exact(reader,size)).decode('ascii')
     elif kind in (1,4):host=str(ipaddress.ip_address(await read_exact(reader,4 if kind==1 else 16)))
     else:raise ValueError('Invalid address type')
     port=struct.unpack('!H',await read_exact(reader,2))[0]
     if not port:raise ValueError('Invalid port')
     upstream,remote=await self.connect(host,port)
     writer.write(b'\x05\x00\x00\x01\x00\x00\x00\x00\x00\x00')
    else:
     headers=first+await asyncio.wait_for(reader.readuntil(b'\r\n\r\n'),TIMEOUT)
     if len(headers)>16384:raise ValueError('Header too large')
     method,target,version=headers.split(b'\r\n',1)[0].decode('ascii').split(' ')
     if method!='CONNECT' or version not in ('HTTP/1.0','HTTP/1.1'):raise ValueError('Only HTTP CONNECT supported')
     host,port=parse_target(target);upstream,remote=await self.connect(host,port)
     writer.write(b'HTTP/1.1 200 Connection Established\r\n\r\n')
    await writer.drain()
   await self.relay(reader,writer,upstream,remote)
  except (OSError,ValueError,asyncio.TimeoutError,asyncio.IncompleteReadError,asyncio.LimitOverrunError):pass
  finally:
   self.active-=1;self.tasks.discard(task)
   for stream in (writer,remote):
    if stream is not None:stream.close();self.writers.discard(stream)
 async def close(self):
  self.closing=True
  for writer in list(self.writers):writer.close()
  for task in list(self.tasks):task.cancel()
  if self.tasks:await asyncio.gather(*self.tasks,return_exceptions=True)
  self.writers.clear()
