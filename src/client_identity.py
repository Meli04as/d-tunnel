"""Read-only ownership check for a local Discord proxy client, no UI or settings."""
import ctypes,ipaddress,socket,struct,sys
from pathlib import Path
from launcher import known_root,owned_discord

class TcpRow(ctypes.Structure):
 _fields_=[(name,ctypes.c_uint32) for name in ('state','local_address','local_port','remote_address','remote_port','pid')]
class TcpTable(ctypes.Structure):
 _fields_=[('count',ctypes.c_uint32),('rows',TcpRow*1)]

def parse_connections(data):
 offset=TcpTable.rows.offset;size=ctypes.sizeof(TcpRow)
 if len(data)<offset:raise RuntimeError('Truncated TCP table')
 count=struct.unpack_from('<I',data)[0]
 if count>65536 or offset+count*size>len(data):raise RuntimeError('Invalid TCP table shape')
 result=[]
 for index in range(count):
  row=TcpRow.from_buffer_copy(data,offset+index*size)
  if row.state!=5:continue
  ip=lambda n:socket.inet_ntoa(struct.pack('<I',n))
  port=lambda n:struct.unpack('!H',struct.pack('<I',n)[:2])[0]
  result.append({'state':row.state,'local':(ip(row.local_address),port(row.local_port)),'remote':(ip(row.remote_address),port(row.remote_port)),'pid':row.pid})
 return result

def connection_rows():
 if sys.platform=='darwin':
  from platform_support import mac_connections
  return mac_connections()
 api=ctypes.WinDLL('iphlpapi',use_last_error=True);call=api.GetExtendedTcpTable
 call.argtypes=[ctypes.c_void_p,ctypes.POINTER(ctypes.c_uint32),ctypes.c_int,ctypes.c_uint32,ctypes.c_int,ctypes.c_uint32];call.restype=ctypes.c_uint32
 size=ctypes.c_uint32(0);status=call(None,ctypes.byref(size),False,socket.AF_INET,5,0)
 if status not in (0,122):raise OSError(status,'TCP owner query failed')
 for _ in range(3):
  if not 4<=size.value<=4*1024*1024:raise RuntimeError('TCP table allocation bound')
  buffer=ctypes.create_string_buffer(size.value);status=call(buffer,ctypes.byref(size),False,socket.AF_INET,5,0)
  if status==0:
   if size.value>len(buffer):raise RuntimeError('TCP table size race')
   return parse_connections(buffer.raw[:size.value])
  if status!=122:raise OSError(status,'TCP owner query failed')
 raise RuntimeError('Unstable TCP table')

def process_path(pid):
 if sys.platform=='darwin':
  from platform_support import mac_process_path
  return mac_process_path(pid)
 if not isinstance(pid,int) or pid<=0:return None
 k=ctypes.WinDLL('kernel32',use_last_error=True)
 k.OpenProcess.argtypes=[ctypes.c_uint32,ctypes.c_int,ctypes.c_uint32];k.OpenProcess.restype=ctypes.c_void_p
 k.CloseHandle.argtypes=[ctypes.c_void_p];k.CloseHandle.restype=ctypes.c_int
 k.QueryFullProcessImageNameW.argtypes=[ctypes.c_void_p,ctypes.c_uint32,ctypes.c_wchar_p,ctypes.POINTER(ctypes.c_uint32)];k.QueryFullProcessImageNameW.restype=ctypes.c_int
 handle=k.OpenProcess(0x1000,False,pid)
 if not handle:return None
 try:
  buffer=ctypes.create_unicode_buffer(32768);size=ctypes.c_uint32(len(buffer))
  return buffer.value if k.QueryFullProcessImageNameW(handle,0,buffer,ctypes.byref(size)) else None
 finally:k.CloseHandle(handle)

def verified_discord_connection(peer,local):
 try:
  if not all(isinstance(pair,tuple) and len(pair)==2 and pair[0]=='127.0.0.1' and isinstance(pair[1],int) and 1<=pair[1]<=65535 for pair in (peer,local)):return False
  select=lambda rows:[row['pid'] for row in rows if row['state']==5 and row['local']==peer and row['remote']==local]
  owners=select(connection_rows())
  if len(owners)!=1:return False
  path=process_path(owners[0])
  if not path or not owned_discord(known_root(),path,'Discord.exe'):return False
  return select(connection_rows())==owners
 except (OSError,RuntimeError,ValueError,TypeError,AttributeError):return False

def valid_https_destination(host,port):
 if not isinstance(host,str) or not isinstance(port,int) or isinstance(port,bool) or port!=443:return False
 h=host.lower().rstrip('.')
 if not h or len(h)>253 or not h.isascii():return False
 try:return ipaddress.ip_address(h).is_global
 except ValueError:pass
 labels=h.split('.')
 if len(labels)<2 or h.endswith(('.local','.localhost','.lan','.internal','.home.arpa')):return False
 return all(label and len(label)<=63 and label[0]!='-' and label[-1]!='-' and all(c.isalnum() or c=='-' for c in label) for label in labels)
