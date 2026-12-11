"""Read-only IPv4 TCP listener ownership, no PowerShell or setting mutations."""
import ctypes,queue,socket,struct,threading


def parse_table(data):
 if len(data)<4:raise RuntimeError('Truncated TCP table')
 count=struct.unpack_from('<I',data)[0]
 if count>65536 or 4+count*24>len(data):raise RuntimeError('Invalid TCP table size/count')
 rows=[]
 for index in range(count):
  state,address,port,remote,remote_port,pid=struct.unpack_from('<6I',data,4+index*24)
  if state!=2:continue
  rows.append({'LocalAddress':socket.inet_ntoa(struct.pack('<I',address)),
   'LocalPort':struct.unpack('!H',struct.pack('<I',port)[:2])[0],'OwningProcess':pid})
 return rows


def native_table():
 api=ctypes.WinDLL('iphlpapi',use_last_error=True)
 call=api.GetExtendedTcpTable
 call.argtypes=[ctypes.c_void_p,ctypes.POINTER(ctypes.c_uint32),ctypes.c_int,ctypes.c_uint32,ctypes.c_int,ctypes.c_uint32]
 call.restype=ctypes.c_uint32
 size=ctypes.c_uint32(0)
 status=call(None,ctypes.byref(size),False,socket.AF_INET,3,0)
 if status not in (0,122):raise OSError(status,'TCP table size query failed')
 for attempt in range(3):
  if not 4<=size.value<=4*1024*1024:raise RuntimeError('TCP table allocation limit')
  buffer=ctypes.create_string_buffer(size.value)
  status=call(buffer,ctypes.byref(size),False,socket.AF_INET,3,0)
  if status==0:
   if size.value>len(buffer):raise RuntimeError('TCP table size race')
   return parse_table(buffer.raw[:size.value])
  if status!=122:raise OSError(status,'TCP table owner query failed')
 raise RuntimeError('TCP table kept changing; no ownership assumption')


def bounded_lookup(port,timeout=.5,fetch=None):
 result=queue.Queue(maxsize=1)
 def read():
  try:result.put((True,(fetch or native_table)()))
  except BaseException as error:result.put((False,error))
 threading.Thread(target=read,daemon=True).start()
 try:ok,value=result.get(timeout=timeout)
 except queue.Empty:raise TimeoutError('Native TCP ownership query exceeded deadline') from None
 if not ok:raise value
 if not isinstance(value,list):raise RuntimeError('Unknown TCP owner result')
 return [row for row in value if row.get('LocalPort')==port]


def confirm_child_owner(child,lookup=None,port=1081):
 lookup=lookup or (lambda:bounded_lookup(port))
 for sample in range(2):
  if child.poll() is not None:raise RuntimeError('Owned worker exited before GO')
  rows=lookup()
  if (not isinstance(rows,list) or len(rows)!=1 or
      rows[0]!={'LocalAddress':'127.0.0.1','LocalPort':port,'OwningProcess':child.pid}):
   raise RuntimeError('TCP owner unknown, non-exclusive, duplicate or mismatched; no GO')
  if child.poll() is not None:raise RuntimeError('Owned worker exited during owner sample')
