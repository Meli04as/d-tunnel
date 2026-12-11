import json, os, subprocess, sys, tempfile
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, sys.argv[2])
built = Path(sys.argv[1]).resolve()
tmp = Path(tempfile.mkdtemp(prefix='dtscn-')).resolve()
home = tmp/'home'; home.mkdir()
os.environ['HOME'] = str(home)
import portable_app as app
disc = tmp/'Discord.app'; disc.mkdir(); bd = tmp/'ciadpi'; bd.write_text('x')
shown = []
res = {}
with patch('portable_app.discord_root', return_value=disc), patch('portable_app.byedpi_path', return_value=bd), \
     patch('portable_app.show', side_effect=lambda *a, **k: shown.append(a)), \
     patch.object(sys, 'frozen', True, create=True), \
     patch.object(sys, 'executable', str(built/'Contents/MacOS/DiscordTunnelPilot')):
    target = home/'Applications/Discord Tünel.app'
    src_links = sorted(str(p.relative_to(built)) for p in built.rglob('*') if p.is_symlink())
    unrelated = home/'Applications/Discord Tünel.app.installing'
    unrelated.mkdir(parents=True); (unrelated/'keep.txt').write_text('mine')
    other = home/'Applications/Other.app'; other.mkdir(); (other/'k').write_text('o')
    app.install()
    res['first_install_links_equal'] = sorted(str(p.relative_to(target)) for p in target.rglob('*') if p.is_symlink()) == src_links
    res['backups_after_first'] = len(list((home/'Applications').glob('Discord Tünel.app.previous-*')))
    (target/'Contents/Resources').mkdir(exist_ok=True)
    (target/'Contents/Resources/OLDMARK').write_text('old1')  # not signature-affecting for this check
    app.install()
    bk = list((home/'Applications').glob('Discord Tünel.app.previous-*'))
    res['backups_after_second'] = len(bk)
    res['backup_has_oldmark'] = (bk[0]/'Contents/Resources/OLDMARK').read_text() == 'old1'
    res['backup_symlinks_preserved'] = sorted(str(p.relative_to(bk[0])) for p in bk[0].rglob('*') if p.is_symlink()) == src_links
    res['new_has_no_oldmark'] = not (target/'Contents/Resources/OLDMARK').exists()
    res['new_links_equal'] = sorted(str(p.relative_to(target)) for p in target.rglob('*') if p.is_symlink()) == src_links
    res['unrelated_installing_preserved'] = (unrelated/'keep.txt').read_text() == 'mine'
    res['other_app_preserved'] = (other/'k').read_text() == 'o'
    res['leftover_install_containers'] = [p.name for p in (home/'Applications').glob('.DiscordTunnel-install-*')]
    v = subprocess.run(['codesign','--verify','--deep','--strict',str(target)],capture_output=True,text=True)
    res['installed_codesign_verify_rc'] = v.returncode
    # rollback with real bundle
    (target/'Contents/Resources/ROLLMARK').write_text('before-fail')
    orig = Path.rename
    def bad(path, dest):
        if path.name == 'DiscordTunnel.app': raise OSError('synthetic swap failure')
        return orig(path, dest)
    try:
        with patch.object(Path, 'rename', bad):
            app.install()
        res['rollback_raised'] = False
    except OSError:
        res['rollback_raised'] = True
    res['rollback_restored'] = (target/'Contents/Resources/ROLLMARK').read_text() == 'before-fail'
    res['rollback_left_staged_container'] = len(list((home/'Applications').glob('.DiscordTunnel-install-*')))
    res['rollback_backups_total'] = len(list((home/'Applications').glob('Discord Tünel.app.previous-*')))
    res['unrelated_still_preserved'] = (unrelated/'keep.txt').read_text() == 'mine'
    # symlink target refusal
    target2 = home/'Applications/Discord Tünel.app'
    real = home/'real-dir'; real.mkdir(); (real/'k').write_text('r')
    import shutil
    # move our target away without deleting: rename to archive then create symlink
    target.rename(home/'archived.app'); target.symlink_to(real)
    try: app.install(); res['symlink_refused'] = False
    except RuntimeError: res['symlink_refused'] = True
    res['symlink_target_untouched'] = target.is_symlink() and (real/'k').read_text() == 'r'
    marker = json.loads((app.state_root()/'installation.json').read_text())
    res['marker_product'] = marker['product']
res['tmp'] = str(tmp)
print(json.dumps(res, indent=1, ensure_ascii=False))
