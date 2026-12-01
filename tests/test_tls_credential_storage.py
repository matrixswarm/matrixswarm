import errno
import datetime
import os
import ssl
import socket
import threading
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "phoenix"))
from matrix_gui.core.utils import cert_loader


class CredentialStorageTests(unittest.TestCase):
    def test_mutual_tls_handshake_with_transient_client_credentials(self):
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'localhost')])
        now = datetime.datetime.now(datetime.timezone.utc)
        cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
                .public_key(key.public_key()).serial_number(x509.random_serial_number())
                .not_valid_before(now - datetime.timedelta(minutes=1))
                .not_valid_after(now + datetime.timedelta(days=1))
                .add_extension(x509.SubjectAlternativeName([x509.DNSName('localhost')]), critical=False)
                .sign(key, hashes.SHA256()))
        cert_pem = cert.public_bytes(serialization.Encoding.PEM).decode()
        key_pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                    serialization.NoEncryption()).decode()
        server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        server.verify_mode = ssl.CERT_REQUIRED
        server.load_verify_locations(cadata=cert_pem)
        with cert_loader.tls_credential_files(cert_pem, key_pem) as (cert_path, key_path):
            server.load_cert_chain(cert_path, key_path)
        client = ssl.create_default_context(cadata=cert_pem)
        cert_loader.load_cert_chain_from_memory(client, cert_pem, key_pem)
        errors = []
        with socket.socket() as listener:
            listener.bind(('127.0.0.1', 0))
            listener.listen(1)
            listener.settimeout(10)
            def serve():
                try:
                    raw, _ = listener.accept()
                    with server.wrap_socket(raw, server_side=True) as connection:
                        self.assertTrue(connection.getpeercert())
                        self.assertEqual(connection.recv(4), b'ping')
                        connection.sendall(b'pong')
                except Exception as exc:
                    errors.append(exc)
            worker = threading.Thread(target=serve, daemon=True)
            worker.start()
            with socket.create_connection(listener.getsockname(), timeout=10) as raw:
                with client.wrap_socket(raw, server_hostname='localhost') as connection:
                    connection.sendall(b'ping')
                    self.assertEqual(connection.recv(4), b'pong')
            worker.join(10)
            self.assertFalse(worker.is_alive())
            self.assertEqual(errors, [])

    def test_openssl_loads_a_real_certificate_and_key(self):
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "phoenix-test")])
        now = datetime.datetime.now(datetime.timezone.utc)
        cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
                .public_key(key.public_key()).serial_number(x509.random_serial_number())
                .not_valid_before(now - datetime.timedelta(minutes=1))
                .not_valid_after(now + datetime.timedelta(days=1)).sign(key, hashes.SHA256()))
        cert_pem = cert.public_bytes(serialization.Encoding.PEM).decode()
        key_pem = key.private_bytes(serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        pin, cert_path, key_path = cert_loader.load_cert_chain_from_memory(context, cert_pem, key_pem)
        self.assertTrue(pin)
        self.assertIsNone(cert_path)
        self.assertIsNone(key_path)

    def test_linux_anonymous_files_are_readable_then_closed(self):
        if not hasattr(os, "memfd_create") or not os.path.isdir("/proc/self/fd"):
            self.skipTest("anonymous Linux descriptors unavailable")
        with cert_loader.tls_credential_files("certificate", "private key") as paths:
            self.assertTrue(all(path.startswith("/proc/self/fd/") for path in paths))
            self.assertEqual([Path(path).read_text() for path in paths], ["certificate", "private key"])
            self.assertTrue(all(os.stat(path).st_mode & 0o777 == 0o600 for path in paths))
        self.assertTrue(all(not os.path.exists(path) for path in paths))

    def test_fallback_is_private_and_removed_on_error(self):
        with patch.object(cert_loader.os, "memfd_create", side_effect=OSError(errno.ENOSYS, "unavailable"), create=True):
            with self.assertRaisesRegex(ValueError, "failure"):
                with cert_loader.tls_credential_files("certificate", "private key") as paths:
                    self.assertEqual([Path(path).read_text() for path in paths], ["certificate", "private key"])
                    if os.name != "nt":
                        self.assertTrue(all(os.stat(path).st_mode & 0o777 == 0o600 for path in paths))
                    raise ValueError("failure")
            self.assertTrue(all(not os.path.exists(path) for path in paths))

    def test_resource_exhaustion_does_not_fall_back(self):
        with patch.object(cert_loader.os, "memfd_create", side_effect=OSError(errno.EMFILE, "too many files"), create=True), \
             patch.object(cert_loader.os.path, "isdir", return_value=True), \
             patch.object(cert_loader.tempfile, "NamedTemporaryFile") as temporary:
            with self.assertRaises(OSError):
                with cert_loader.tls_credential_files("cert", "key"):
                    pass
            temporary.assert_not_called()
