"""One bounded live public-HTTPS preflight using ONLY our own ciadpi child on a fresh loopback port.
No Discord launch, no system network change. Packaged algorithm: start_owned_upstream + private DoH + TLS HEAD."""
import asyncio, json, ssl, subprocess, sys
sys.path.insert(0, sys.argv[1])
import bridge, portable_app as app
from platform_support import byedpi_path
import tls_trust

out = {'presets': [], 'trust_roots_default_env': tls_trust.trusted_context().cert_store_stats()['x509_ca']}


def lsof_pid(port):
    r = subprocess.run(['lsof', '-nP', f'-iTCP:{port}', '-sTCP:LISTEN', '-Fp'], capture_output=True, text=True, timeout=10)
    return [int(x[1:]) for x in r.stdout.split() if x.startswith('p')]


async def main():
    binary = byedpi_path()
    out['binary'] = str(binary)
    for index, preset in enumerate(app.PRESETS):
        row = {'preset_index': index}
        child = None
        try:
            child, port = await app.start_owned_upstream(binary, preset)
            row.update(port=port, child_pid=child.pid, listener_pids=lsof_pid(port))
            row['listener_is_own_child'] = row['listener_pids'] == [child.pid]
            bridge.UPSTREAM_PORT = port
            res = bridge.Resolver()
            try:
                data = await res.query('updates.discord.com')
                row['doh_status'] = data.get('Status')
                row['doh_has_A'] = any(a.get('type') == 1 for a in data.get('Answer', []))
            except Exception as e:
                row['doh_error'] = type(e).__name__
            try:
                row['tls_head_ok'] = await app.test_transport()
            except Exception as e:
                row['tls_head_error'] = type(e).__name__
                if isinstance(e, ssl.SSLCertVerificationError):
                    row['tls_verify_code'] = e.verify_code
        except Exception as e:
            row['error'] = type(e).__name__
        finally:
            if child is not None:
                app.stop_owned(child)
                row['child_exited'] = child.poll() is not None
                row['port_released'] = lsof_pid(row['port']) == [] if 'port' in row else None
        out['presets'].append(row)
        if row.get('tls_head_ok'):
            break

asyncio.run(main())
print(json.dumps(out, indent=1))
