import os; os.environ['DT_HEADLESS'] = '1'  # never open windows during tests
import asyncio,ipaddress,unittest
from unittest.mock import AsyncMock,patch
from bridge import Resolver,Bridge,parse_target,read_exact,socks_connect

class FakeWriter:
 def __init__(self):self.data=b'';self.closed=False
 def write(self,data):self.data+=data
 async def drain(self):pass
 def close(self):self.closed=True
 async def wait_closed(self):pass

def reader(data):
 r=asyncio.StreamReader();r.feed_data(data);r.feed_eof();return r

class ProtocolTests(unittest.IsolatedAsyncioTestCase):
 def test_target_validation(self):
  self.assertEqual(parse_target('discord.com:443'),('discord.com',443))
  for value in ('discord.com','x:0','x:65536','a\r\nb:443','user@host:80'):
   with self.assertRaises(ValueError):parse_target(value)
 async def test_socks_domain_connect(self):
  w=FakeWriter();r=reader(b'\x05\x00\x05\x00\x00\x01\x00\x00\x00\x00\x00\x00')
  await socks_connect(r,w,'8.8.8.8',443)
  self.assertEqual(w.data[:3],b'\x05\x01\x00')
  self.assertIn(ipaddress.IPv4Address('8.8.8.8').packed,w.data)
 async def test_socks_failure(self):
  with self.assertRaises(OSError):await socks_connect(reader(b'\x05\xff'),FakeWriter(),'8.8.8.8',443)
 async def test_http_connect(self):
  b=Bridge();b.connect=AsyncMock(return_value=(reader(b''),FakeWriter()))
  b.relay=AsyncMock();w=FakeWriter()
  await b.handle(reader(b'CONNECT discord.com:443 HTTP/1.1\r\nHost: discord.com\r\n\r\n'),w)
  self.assertIn(b'200 Connection Established',w.data)
  b.connect.assert_awaited_once_with('discord.com',443)
  self.assertTrue(w.closed)
 async def test_socks_incoming_domain(self):
  b=Bridge();b.connect=AsyncMock(return_value=(reader(b''),FakeWriter()));b.relay=AsyncMock();w=FakeWriter()
  domain=b'discord.com'
  await b.handle(reader(b'\x05\x01\x00\x05\x01\x00\x03'+bytes([len(domain)])+domain+b'\x01\xbb'),w)
  b.connect.assert_awaited_once_with('discord.com',443)
  self.assertEqual(w.data[:2],b'\x05\x00')
 async def test_udp_not_claimed(self):
  b=Bridge();b.connect=AsyncMock();w=FakeWriter()
  await b.handle(reader(b'\x05\x01\x00\x05\x03\x00\x01\x01\x01\x01\x01\x00\x35'),w)
  b.connect.assert_not_awaited();self.assertTrue(w.closed)
 async def test_plain_http_denied(self):
  b=Bridge();b.connect=AsyncMock();w=FakeWriter()
  await b.handle(reader(b'GET http://discord.com/ HTTP/1.1\r\n\r\n'),w)
  b.connect.assert_not_awaited();self.assertTrue(w.closed)
 async def test_doh_content_length_and_tls_identity(self):
  w=FakeWriter();w.start_tls=AsyncMock()
  body=b'{"Status":0,"Answer":[]}'
  response=b'HTTP/1.1 200 OK\r\nContent-Length: '+str(len(body)).encode()+b'\r\n\r\n'+body
  r=reader(response.replace(b'\\r\\n',b'\r\n'))
  with patch('bridge.asyncio.open_connection',AsyncMock(return_value=(r,w))),patch('bridge.socks_connect',AsyncMock()) as upstream:
   result=await Resolver().query('discord.com')
  self.assertEqual(result['Status'],0)
  upstream.assert_awaited_once_with(r,w,'1.1.1.1',443)
  self.assertEqual(w.start_tls.call_args.kwargs['server_hostname'],'cloudflare-dns.com')
  self.assertTrue(w.closed)
 async def test_doh_cancel_closes_owned_socket(self):
  w=FakeWriter();w.start_tls=AsyncMock();r=asyncio.StreamReader()
  with patch('bridge.asyncio.open_connection',AsyncMock(return_value=(r,w))),patch('bridge.socks_connect',AsyncMock()):
   task=asyncio.create_task(Resolver().query('discord.com'))
   await asyncio.sleep(0);task.cancel()
   with self.assertRaises(asyncio.CancelledError):await task
  self.assertTrue(w.closed)
 async def test_cache_ttl_clamped(self):
  clock=[0];r=Resolver(now=lambda:clock[0]);r.query=AsyncMock(return_value={'Status':0,'Answer':[{'type':1,'data':'8.8.8.8','TTL':9999}]})
  self.assertEqual(await r.resolve('discord.com'),'8.8.8.8')
  clock[0]=299;await r.resolve('discord.com');self.assertEqual(r.query.await_count,1)
  clock[0]=300;await r.resolve('discord.com');self.assertEqual(r.query.await_count,2)
 async def test_no_dns_fallback_or_private_destination(self):
  r=Resolver();r.query=AsyncMock(return_value={'Status':3})
  with self.assertRaises(OSError):await r.resolve('discord.com')
  with self.assertRaises(ValueError):await r.resolve('127.0.0.1')
 async def test_eof_bounded(self):
  with self.assertRaises(asyncio.IncompleteReadError):await read_exact(reader(b''),1)
 async def test_shutdown_closes_only_own_connections(self):
  b=Bridge();w=FakeWriter();b.writers.add(w);await b.close();self.assertTrue(w.closed)

if __name__=='__main__':unittest.main()
