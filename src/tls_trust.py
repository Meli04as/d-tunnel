"""TLS trust for own public HTTPS checks.

Keeps OS/OpenSSL default trust and additionally loads the public Mozilla root
bundle shipped inside the app (certifi). Verification is never relaxed: every
context is CERT_REQUIRED with check_hostname=True. Public CA roots only; no
private keys or personal certificates.
"""
import ssl

MIN_ROOTS = 50  # certifi ships ~110+; far below that means a broken store.


def bundled_cafile():
    try:
        import certifi
    except ImportError:
        return None
    return certifi.where()


def trusted_context(use_default=True, cafile=None):
    if use_default:
        context = ssl.create_default_context()
    else:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
    bundle = cafile or bundled_cafile()
    if bundle:
        context.load_verify_locations(cafile=bundle)
    if context.verify_mode != ssl.CERT_REQUIRED or not context.check_hostname:
        raise RuntimeError('TLS doğrulaması kapatılamaz.')
    if context.cert_store_stats().get('x509_ca', 0) < MIN_ROOTS:
        raise RuntimeError('Güvenilir kök sertifika deposu bulunamadı veya eksik.')
    return context
