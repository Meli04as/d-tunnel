import os; os.environ['DT_HEADLESS'] = '1'  # never open windows during tests
"""Offline proof: usable public CA store even with absent host trust. No network."""
import json, os, shutil, ssl, subprocess, sys, tempfile, threading, unittest
from pathlib import Path
from unittest.mock import patch

import bridge
import portable_app as app
import tls_trust

SRC = str(Path(__file__).resolve().parents[1] / 'src')


class TrustStoreTests(unittest.TestCase):
    def test_bundle_alone_is_usable_and_strict(self):
        context = tls_trust.trusted_context(use_default=False)
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(context.check_hostname)
        self.assertGreaterEqual(context.cert_store_stats()['x509_ca'], 50)

    def test_default_plus_bundle_is_strict(self):
        context = tls_trust.trusted_context()
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(context.check_hostname)

    @unittest.skipIf(sys.platform == 'win32', 'Windows Python also reads the OS certificate store')
    def test_empty_host_trust_per_process(self):
        """Synthetic empty SSL_CERT_FILE/SSL_CERT_DIR in a child process only."""
        code = ('import sys;sys.path.insert(0,%r);import ssl,json,tls_trust;' % SRC +
                'e=ssl.create_default_context().cert_store_stats()["x509_ca"];'
                'c=tls_trust.trusted_context();'
                'print(json.dumps({"default_only":e,"with_bundle":c.cert_store_stats()["x509_ca"],'
                '"mode":int(c.verify_mode),"host":c.check_hostname}))')
        env = {'PATH': os.environ.get('PATH', ''),
               'SSL_CERT_FILE': '/nonexistent/none.pem', 'SSL_CERT_DIR': '/nonexistent/none'}
        out = subprocess.run([sys.executable, '-I', '-c', code], env=env, capture_output=True,
                             text=True, timeout=60, check=True)
        data = json.loads(out.stdout.strip().splitlines()[-1])
        self.assertEqual(data['default_only'], 0)  # synthetic: host trust really absent
        self.assertGreaterEqual(data['with_bundle'], 50)
        self.assertEqual(data['mode'], int(ssl.CERT_REQUIRED))
        self.assertTrue(data['host'])

    def test_missing_bundle_and_empty_default_fails_closed(self):
        with patch('tls_trust.bundled_cafile', return_value=None), \
             patch('tls_trust.ssl.create_default_context') as default:
            empty = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            default.return_value = empty
            with self.assertRaises(RuntimeError):
                tls_trust.trusted_context()

    def test_production_call_sites_use_trusted_context(self):
        for name in ('bridge.py', 'portable_app.py'):
            text = (Path(SRC) / name).read_text(encoding='utf-8')
            self.assertNotIn('create_default_context', text)
            self.assertNotIn('CERT_NONE', text)
            self.assertNotIn('check_hostname=False', text.replace(' ', ''))
            self.assertIn('trusted_context()', text)

    def test_self_test_reports_ca_assertions(self):
        result = app.self_test()
        self.assertGreaterEqual(result['ca_bundled_roots'], 50)
        self.assertEqual(result['tls_verify'], 'CERT_REQUIRED+check_hostname')

    @unittest.skipUnless(shutil.which('openssl'), 'openssl CLI not available')
    def test_untrusted_synthetic_server_still_rejected(self):
        """Local self-signed synthetic server must fail verification (strictness kept)."""
        with tempfile.TemporaryDirectory() as temp:
            key, cert = Path(temp) / 'k.pem', Path(temp) / 'c.pem'
            subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-keyout', str(key),
                            '-out', str(cert), '-days', '1', '-subj', '/CN=localhost',
                            '-addext', 'subjectAltName=DNS:localhost'],
                           check=True, capture_output=True, timeout=60)
            server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            server_context.load_cert_chain(str(cert), str(key))
            import socket
            listener = socket.socket()
            listener.bind(('127.0.0.1', 0))
            listener.listen(1)
            listener.settimeout(10)

            def serve():
                try:
                    conn, _ = listener.accept()
                    try:
                        server_context.wrap_socket(conn, server_side=True).close()
                    except (ssl.SSLError, OSError):
                        conn.close()
                except OSError:
                    pass
            thread = threading.Thread(target=serve, daemon=True)
            thread.start()
            try:
                with socket.create_connection(('127.0.0.1', listener.getsockname()[1]), timeout=10) as raw:
                    with self.assertRaises(ssl.SSLCertVerificationError):
                        tls_trust.trusted_context().wrap_socket(raw, server_hostname='localhost')
            finally:
                listener.close()
                thread.join(5)


if __name__ == '__main__':
    unittest.main()
