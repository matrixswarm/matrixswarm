import errno
import hashlib
import os
import ssl
import tempfile
from contextlib import contextmanager

from cryptography import x509
from cryptography.hazmat.primitives import serialization
from matrix_gui.core.utils.spki_utils import extract_spki_pin_from_der


@contextmanager
def tls_credential_files(cert_pem: str, key_pem: str):
    """Expose PEMs briefly via anonymous Linux memory, or private temp files."""
    fds = []
    paths = []
    try:
        memfd = getattr(os, "memfd_create", None)
        if memfd is not None and os.path.isdir("/proc/self/fd"):
            try:
                for name, pem in (("phoenix-cert", cert_pem), ("phoenix-key", key_pem)):
                    fd = memfd(name, getattr(os, "MFD_CLOEXEC", 0))
                    fds.append(fd)
                    os.fchmod(fd, 0o600)
                    with os.fdopen(os.dup(fd), "wb") as stream:
                        stream.write(pem.encode("utf-8"))
                    path = f"/proc/self/fd/{fd}"
                    # Check the proc filesystem is usable before choosing it.
                    with open(path, "rb"):
                        pass
                    paths.append(path)
            except OSError as exc:
                if exc.errno not in (errno.ENOSYS, errno.ENOTSUP, errno.EPERM,
                                     errno.EACCES, errno.ENOENT):
                    raise
                for fd in fds:
                    os.close(fd)
                fds.clear()
                paths.clear()

        if not paths:
            for pem in (cert_pem, key_pem):
                with tempfile.NamedTemporaryFile(
                    mode="w", delete=False, suffix=".pem", encoding="utf-8"
                ) as stream:
                    paths.append(stream.name)
                    os.chmod(stream.name, 0o600)
                    stream.write(pem)
        yield tuple(paths)
    finally:
        cleanup_error = None
        if fds:
            for fd in fds:
                try:
                    os.close(fd)
                except OSError as exc:
                    cleanup_error = cleanup_error or exc
        else:
            for path in paths:
                try:
                    os.unlink(path)
                except FileNotFoundError:
                    pass
                except OSError as exc:
                    cleanup_error = cleanup_error or exc
        if cleanup_error:
            raise RuntimeError("Failed to remove temporary TLS credential material") from cleanup_error


def load_cert_chain_from_memory(ctx: ssl.SSLContext, cert_pem: str, key_pem: str):
    """Load the certificate chain and return its SPKI pin and transient paths."""
    with tls_credential_files(cert_pem, key_pem) as (cert_path, key_path):
        ctx.load_cert_chain(certfile=cert_path, keyfile=key_path)
        fingerprint = hashlib.sha256(cert_pem.encode()).hexdigest()[:16]
        print(f"[CERT_LOADER] Loaded cert_fp={fingerprint}")
        cert = x509.load_pem_x509_certificate(cert_pem.encode())
        cert_der = cert.public_bytes(serialization.Encoding.DER)
        pin = extract_spki_pin_from_der(cert_der)
        return pin, None, None


def load_ca_into_context(ctx: ssl.SSLContext, ca_pem: str):
    """Load a CA certificate directly from its PEM string."""
    ctx.load_verify_locations(cadata=ca_pem)
