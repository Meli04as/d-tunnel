import os; os.environ['DT_HEADLESS'] = '1'  # never open windows during tests
import asyncio,unittest,tempfile
from pathlib import Path
from unittest.mock import patch,Mock,AsyncMock,MagicMock
import portable_app as app
from platform_support import child_environment
class PortableTests(unittest.TestCase):
 def test_selftest_does_not_install_launch_or_touch_network(self):
  with patch('portable_app.socket.socket') as network,patch('portable_app.subprocess.Popen') as process,patch('portable_app.install') as install:
   self.assertEqual(app.self_test()['offline_self_test'],'PASS')
   network.assert_not_called();process.assert_not_called();install.assert_not_called()
 def test_updater_environment_does_not_change_system(self):
  source={'PATH':'synthetic','NO_PROXY':'*','HTTP_PROXY':'old'};env=child_environment(source,54321)
  self.assertEqual(source['HTTP_PROXY'],'old');self.assertNotIn('NO_PROXY',env)
  self.assertEqual(env['HTTPS_PROXY'],'http://127.0.0.1:54321')
 def test_missing_dependency_does_not_create_installation(self):
  with tempfile.TemporaryDirectory() as temp:
   folder=Path(temp)/'not-created'
   with patch('portable_app.discord_root',return_value=Path(temp)),patch('portable_app.state_root',return_value=folder),patch('portable_app.byedpi_path',side_effect=RuntimeError('missing')):
    with self.assertRaises(RuntimeError):app.install()
   self.assertFalse(folder.exists())
 def test_stop_owned_child_only(self):
  child=Mock();child.poll.return_value=None;app.stop_owned(child)
  child.terminate.assert_called_once();child.wait.assert_called_once_with(timeout=3);child.kill.assert_not_called()
 def test_single_instance_and_release(self):
  with tempfile.TemporaryDirectory() as temp:
   path=Path(temp)/'runtime.lock'
   with app.SingleInstance(path):
    with self.assertRaises(RuntimeError):
     with app.SingleInstance(path):pass
   with app.SingleInstance(path):pass
class LifecycleTests(unittest.IsolatedAsyncioTestCase):
 def setUp(self):
  present=patch('portable_app.discord_absent',return_value=False);present.start();self.addCleanup(present.stop)
 async def test_existing_discord_is_never_killed_or_relaunched(self):
  with patch('portable_app.state_root',return_value=Path('synthetic')),patch('portable_app.byedpi_path',return_value=Path('synthetic/ciadpi')),patch('portable_app.SingleInstance'),patch('portable_app.discord_running',return_value=True),patch('portable_app.start_owned_upstream',new_callable=AsyncMock) as start:
   with self.assertRaises(RuntimeError):await app.supervise()
   start.assert_not_awaited()
 async def test_full_exit_grace_stops_only_own_upstream(self):
  child=Mock();child.poll.return_value=None;server=Mock();server.sockets=[Mock()];server.sockets[0].getsockname.return_value=('127.0.0.1',54321);server.wait_closed=AsyncMock()
  proxy=Mock();proxy.close=AsyncMock();proxy.connected=0;proxy.external=0;proxy.rejected=0
  with patch('portable_app.state_root',return_value=Path('synthetic')),patch('portable_app.discord_root',return_value=Path('synthetic/Discord')),patch('portable_app.byedpi_path',return_value=Path('synthetic/ciadpi')),patch('portable_app.SingleInstance'),patch('portable_app.discord_running',side_effect=[False,False,True]+[False]*30),patch('portable_app.discord_proxied',return_value=True),patch('portable_app.suppress_discord_autostart',return_value=False),patch('portable_app.start_owned_upstream',new_callable=AsyncMock,return_value=(child,55555)),patch('portable_app.test_transport',new_callable=AsyncMock,return_value=True),patch('portable_app.OwnedBridge',return_value=proxy),patch('portable_app.asyncio.start_server',new_callable=AsyncMock,return_value=server),patch('portable_app.launch_discord') as launch,patch('portable_app.clock',side_effect=range(0,1000,7)),patch('portable_app.asyncio.sleep',new_callable=AsyncMock),patch('portable_app.status_write'),patch('portable_app.stop_owned') as stop:
   await app.supervise()
   launch.assert_called_once_with(Path('synthetic/Discord'),54321,None);stop.assert_called_once_with(child);server.close.assert_called_once();proxy.close.assert_awaited_once()
 async def test_unverified_upstream_never_adopted(self):
  child=Mock();child.pid=777;child.poll.return_value=None
  with patch('portable_app.free_port',return_value=55555),patch('portable_app.subprocess.Popen',return_value=child),patch('portable_app.listener_owned',return_value=False),patch('portable_app.asyncio.sleep',new_callable=AsyncMock),patch('portable_app.stop_owned') as stop:
   with self.assertRaises(RuntimeError):await app.start_owned_upstream(Path('synthetic/ciadpi'),())
   stop.assert_called_once_with(child)
 async def test_unknown_external_client_is_rejected_before_dns(self):
  b=app.OwnedBridge()
  with patch.object(b.resolver,'resolve',new_callable=AsyncMock) as resolve:
   with self.assertRaises(ValueError):await b.connect('api.provider.example',443)
   resolve.assert_not_awaited()

 async def test_proxy_cleanup_error_still_stops_owned_child(self):
  child=Mock();child.poll.return_value=None;server=Mock();server.sockets=[Mock()];server.sockets[0].getsockname.return_value=('127.0.0.1',54321);server.wait_closed=AsyncMock()
  proxy=Mock();proxy.close=AsyncMock(side_effect=RuntimeError('synthetic close failure'));proxy.connected=0;proxy.external=0;proxy.rejected=0
  with patch('portable_app.state_root',return_value=Path('synthetic')),patch('portable_app.discord_root',return_value=Path('synthetic/Discord')),patch('portable_app.byedpi_path',return_value=Path('synthetic/ciadpi')),patch('portable_app.SingleInstance'),patch('portable_app.discord_running',side_effect=[False,False,True]+[False]*30),patch('portable_app.discord_proxied',return_value=True),patch('portable_app.suppress_discord_autostart',return_value=False),patch('portable_app.start_owned_upstream',new_callable=AsyncMock,return_value=(child,55555)),patch('portable_app.test_transport',new_callable=AsyncMock,return_value=True),patch('portable_app.OwnedBridge',return_value=proxy),patch('portable_app.asyncio.start_server',new_callable=AsyncMock,return_value=server),patch('portable_app.launch_discord'),patch('portable_app.clock',side_effect=range(0,1000,7)),patch('portable_app.asyncio.sleep',new_callable=AsyncMock),patch('portable_app.status_write'),patch('portable_app.stop_owned') as stop:
   with self.assertRaises(RuntimeError):await app.supervise()
   stop.assert_called_once_with(child)
class ShortcutTests(unittest.TestCase):
 def test_foreign_shortcut_not_overwritten(self):
  from platform_support import ensure_shortcut_available
  with patch('platform_support.powershell',return_value={'exists':True,'target':'C:/other/app.exe','arguments':'--other'}):
   with self.assertRaises(RuntimeError):ensure_shortcut_available(Path('C:/synthetic/DTunnel.exe'))

class CensusTests(unittest.TestCase):
 def test_exited_updater_is_ignored(self):
  from platform_support import discord_running
  with patch('platform_support.WINDOWS',True),patch('platform_support.powershell',return_value=[{'Name':'Update.exe','ProcessId':777,'ExecutablePath':None}]),patch('client_identity.process_path',return_value=None),patch('platform_support.process_alive',return_value=False):
   self.assertFalse(discord_running(Path('synthetic')))
 def test_living_unreadable_updater_remains_unknown(self):
  from platform_support import discord_running
  with patch('platform_support.WINDOWS',True),patch('platform_support.powershell',return_value=[{'Name':'Update.exe','ProcessId':777,'ExecutablePath':None}]),patch('client_identity.process_path',return_value=None),patch('platform_support.process_alive',return_value=True):
   with self.assertRaises(RuntimeError):discord_running(Path('synthetic'))

class MacPlatformTests(unittest.TestCase):
 def test_census_uses_kernel_path_not_truncated_comm(self):
  import platform_support as platform
  root=Path('/synthetic/User With Spaces/Applications/Discord.app')
  result=Mock(returncode=0,stdout='77\n')
  with patch('platform_support.WINDOWS',False),patch('platform_support.run',return_value=result),patch('platform_support.mac_process_path',return_value=str(root/'Contents/MacOS/Discord')):
   self.assertTrue(platform.discord_running(root))
 def test_other_bundle_is_not_discord(self):
  import platform_support as platform
  with patch('platform_support.WINDOWS',False),patch('platform_support.run',return_value=Mock(returncode=0,stdout='77\n')),patch('platform_support.mac_process_path',return_value='/synthetic/Other.app/Contents/MacOS/Discord'):
   self.assertFalse(platform.discord_running(Path('/synthetic/Discord.app')))
 def test_lsof_exact_ipv4_tuple(self):
  from platform_support import mac_connections
  result=Mock(returncode=0,stdout='p77\nn127.0.0.1:50000->127.0.0.1:54321\np88\nn192.0.2.1:50000->127.0.0.1:54321\n')
  with patch('platform_support.run',return_value=result):
   self.assertEqual(mac_connections(),[{'state':5,'local':('127.0.0.1',50000),'remote':('127.0.0.1',54321),'pid':77}])

class SafeMacReplacementTests(unittest.TestCase):
 def bundle(self,root,name,value):
  path=root/name;(path/'Contents/MacOS').mkdir(parents=True)
  (path/'Contents/MacOS/DTunnel').write_text(value)
  return path
 def test_unknown_installing_directory_is_preserved(self):
  with tempfile.TemporaryDirectory() as temp:
   root=Path(temp);source=self.bundle(root,'Source.app','new');target=root/'Discord Tünel.app'
   foreign=root/'Discord Tünel.app.installing';foreign.mkdir();(foreign/'keep.txt').write_text('mine')
   app.copy_mac_bundle(source,target,False)
   self.assertEqual((foreign/'keep.txt').read_text(),'mine')
 def test_old_bundle_is_backed_up_not_deleted(self):
  with tempfile.TemporaryDirectory() as temp:
   root=Path(temp);source=self.bundle(root,'Source.app','new');target=self.bundle(root,'Discord Tünel.app','old')
   app.copy_mac_bundle(source,target,True)
   self.assertEqual((target/'Contents/MacOS/DTunnel').read_text(),'new')
   backups=list(root.glob('Discord Tünel.app.previous-*'));self.assertEqual(len(backups),1)
   self.assertEqual((backups[0]/'Contents/MacOS/DTunnel').read_text(),'old')
 def test_foreign_app_stays_unchanged_even_with_marker(self):
  with tempfile.TemporaryDirectory() as temp:
   root=Path(temp);source=self.bundle(root,'Source.app','new');target=root/'Discord Tünel.app';target.mkdir();(target/'keep.txt').write_text('mine')
   with self.assertRaises(RuntimeError):app.copy_mac_bundle(source,target,True)
   self.assertEqual((target/'keep.txt').read_text(),'mine')
 def test_failed_swap_restores_old_bundle(self):
  with tempfile.TemporaryDirectory() as temp:
   root=Path(temp);source=self.bundle(root,'Source.app','new');target=self.bundle(root,'Discord Tünel.app','old');original=Path.rename
   def rename(path,destination):
    if path.name=='DTunnel.app':raise OSError('synthetic swap failure')
    return original(path,destination)
   with patch.object(Path,'rename',rename):
    with self.assertRaises(OSError):app.copy_mac_bundle(source,target,True)
   self.assertEqual((target/'Contents/MacOS/DTunnel').read_text(),'old')


# Isolate from the real ~/Library/Application Support/discord on the test machine.
_bases_patch = None


def setUpModule():
    global _bases_patch
    from unittest.mock import patch as _patch
    _bases_patch = _patch.multiple('platform_support', mac_discord_bases=lambda root: [root],
                                    mac_updated_bundle=lambda item: None)
    _bases_patch.start()


def tearDownModule():
    _bases_patch.stop()
