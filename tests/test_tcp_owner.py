import os; os.environ['DT_HEADLESS'] = '1'  # never open windows during tests
import struct,unittest
from unittest.mock import Mock,patch
from tcp_owner import parse_table,bounded_lookup,confirm_child_owner
ROW=struct.pack('<6I',2,0x0100007f,0x3904,0,0,123)
class NativeTests(unittest.TestCase):
 def test_table_endianness_pid_and_listen_state(self):
  row=parse_table(struct.pack('<I',1)+ROW)[0]
  self.assertEqual(row,{'LocalAddress':'127.0.0.1','LocalPort':1081,'OwningProcess':123})
 def test_malformed_table_failclosed(self):
  for data in (b'',struct.pack('<I',2)+ROW,struct.pack('<I',0xffffffff)):
   with self.assertRaises(RuntimeError):parse_table(data)
 def test_nonlistener_not_adopted(self):
  self.assertEqual(parse_table(struct.pack('<I',1)+struct.pack('<6I',5,0x0100007f,0x3904,0,0,123)),[])
 def test_timeout_no_fallback(self):
  import threading
  event=threading.Event()
  try:
   with self.assertRaises(TimeoutError):bounded_lookup(1081,timeout=.01,fetch=lambda:event.wait(.2))
  finally:event.set()
 def test_native_error_propagates(self):
  def fail():raise OSError('access denied')
  with self.assertRaises(OSError):bounded_lookup(1081,fetch=fail)
 def test_duplicate_mismatch_unknown_failclosed(self):
  child=Mock(pid=123);child.poll.return_value=None
  row={'LocalAddress':'127.0.0.1','LocalPort':1081,'OwningProcess':123}
  for rows in ([],None,[row,row],[dict(row,OwningProcess=999)],[dict(row,LocalAddress='0.0.0.0')]):
   with self.assertRaises(RuntimeError):confirm_child_owner(child,lookup=lambda:rows)
 def test_two_consistent_samples_and_retained_child_alive(self):
  child=Mock(pid=123);child.poll.return_value=None
  row={'LocalAddress':'127.0.0.1','LocalPort':1081,'OwningProcess':123}
  lookup=Mock(return_value=[row]);confirm_child_owner(child,lookup=lookup)
  self.assertEqual(lookup.call_count,2)
 def test_worker_exit_and_owner_race(self):
  row={'LocalAddress':'127.0.0.1','LocalPort':1081,'OwningProcess':123}
  child=Mock(pid=123);child.poll.side_effect=[None,1]
  with self.assertRaises(RuntimeError):confirm_child_owner(child,lookup=lambda:[row])
  child=Mock(pid=123);child.poll.return_value=None
  with self.assertRaises(RuntimeError):confirm_child_owner(child,lookup=Mock(side_effect=[[row],[dict(row,OwningProcess=999)]]))
if __name__=='__main__':unittest.main()
