"""HTTPS for the local network.

Headset browsers only offer WebXR on secure pages, and no public authority will issue a
certificate for a private address. So blip keeps its own small certificate authority
(created once; private key readable only by this user) and signs a fresh server certificate
for this machine's current names and addresses at each start. A device trusts the pages by
installing the authority's public certificate.
"""

import atexit
import datetime
import ipaddress
import os
import shutil
import socket
import tempfile
from dataclasses import dataclass
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import pkcs12
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from .store import data_dir


@dataclass
class ServerCertificate:
    cert_file: str          # PEM files in a private temporary folder, removed when blip exits
    key_file: str
    authority_der: bytes    # the authority's public certificate, for devices to install


def _name(common_name: str) -> x509.Name:
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)])


def _usage(**flags: bool) -> x509.KeyUsage:
    names = ("digital_signature", "content_commitment", "key_encipherment", "data_encipherment", "key_agreement",
             "key_cert_sign", "crl_sign", "encipher_only", "decipher_only")
    return x509.KeyUsage(**{name: flags.get(name, False) for name in names})


def _load_or_create_authority(path: Path):
    now = datetime.datetime.now(datetime.timezone.utc)
    if path.exists():
        for password in (None, b""):
            try:
                key, certificate, _ = pkcs12.load_key_and_certificates(path.read_bytes(), password)
            except ValueError:
                continue
            if key is not None and certificate is not None and \
                    certificate.not_valid_after_utc > now + datetime.timedelta(days=30):
                return key, certificate
            break       # readable but expiring: replace it

    key = ec.generate_private_key(ec.SECP256R1())
    name = _name(f"blip local authority ({socket.gethostname()})")
    certificate = (x509.CertificateBuilder()
                   .subject_name(name).issuer_name(name).public_key(key.public_key())
                   .serial_number(x509.random_serial_number())
                   .not_valid_before(now - datetime.timedelta(days=1))
                   .not_valid_after(now + datetime.timedelta(days=3650))
                   .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
                   .add_extension(_usage(key_cert_sign=True, crl_sign=True), critical=True)
                   .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
                   .sign(key, hashes.SHA256()))
    path.parent.mkdir(parents=True, exist_ok=True)
    # Created private to this user from the start, never briefly readable by others.
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as file:
        file.write(pkcs12.serialize_key_and_certificates(b"blip", key, certificate, None,
                                                         serialization.NoEncryption()))
    return key, certificate


def create(dns_names: list[str], addresses: list[str]) -> ServerCertificate:
    authority_key, authority = _load_or_create_authority(data_dir() / "local-ca.pfx")

    key = ec.generate_private_key(ec.SECP256R1())
    names = [x509.DNSName(name) for name in dict.fromkeys(dns_names)]
    names += [x509.IPAddress(ipaddress.ip_address(address)) for address in dict.fromkeys(addresses)]
    now = datetime.datetime.now(datetime.timezone.utc)
    # Apple devices reject server certificates valid for much more than a year.
    until = min(now + datetime.timedelta(days=390), authority.not_valid_after_utc)
    try:
        authority_id = x509.AuthorityKeyIdentifier.from_issuer_subject_key_identifier(
            authority.extensions.get_extension_for_class(x509.SubjectKeyIdentifier).value)
    except x509.ExtensionNotFound:
        authority_id = x509.AuthorityKeyIdentifier.from_issuer_public_key(authority.public_key())
    certificate = (x509.CertificateBuilder()
                   .subject_name(_name("blip")).issuer_name(authority.subject).public_key(key.public_key())
                   .serial_number(x509.random_serial_number())
                   .not_valid_before(now - datetime.timedelta(days=1)).not_valid_after(until)
                   .add_extension(x509.SubjectAlternativeName(names), critical=False)
                   .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
                   .add_extension(_usage(digital_signature=True), critical=True)
                   .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
                   .add_extension(authority_id, critical=False)
                   .sign(authority_key, hashes.SHA256()))

    # The web server reads its certificate from files, so they go in a folder only this user can open.
    folder = tempfile.mkdtemp(prefix="blip-tls-")
    atexit.register(shutil.rmtree, folder, ignore_errors=True)
    cert_file, key_file = os.path.join(folder, "server.pem"), os.path.join(folder, "server.key")
    with open(cert_file, "wb") as file:
        file.write(certificate.public_bytes(serialization.Encoding.PEM))
    with os.fdopen(os.open(key_file, os.O_WRONLY | os.O_CREAT, 0o600), "wb") as file:
        file.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                     serialization.NoEncryption()))
    return ServerCertificate(cert_file, key_file, authority.public_bytes(serialization.Encoding.DER))
