"""File checkpoints for the private LOTNEXO relay."""

from dataclasses import dataclass
from hashlib import file_digest, sha256
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from hold_package import FILE_LIMIT
from s1_acceptance import StopRun


CHUNK_BYTES = 512 * 1024
MAX_ARCHIVE = 24 * FILE_LIMIT + 32_768
SEAL_OVERHEAD = 32 + 12 + 16
HEX64 = re.compile(r'[a-f0-9]{64}')


def checksum(path):
    with path.open('rb') as source:
        return file_digest(source, 'sha256').hexdigest()


@dataclass(frozen=True)
class ArchiveSpec:
    size: int
    sha256: str

    def __post_init__(self):
        if not 0 < self.size <= MAX_ARCHIVE or not HEX64.fullmatch(self.sha256):
            raise ValueError('Invalid sealed archive specification')

    @property
    def sealed_size(self):
        return self.size + SEAL_OVERHEAD

    def matches(self, path):
        return path.stat().st_size == self.size and checksum(path) == self.sha256


def atomic_file(path, write, *, exclusive=False):
    """Publish private bytes only after a complete successful write."""
    with NamedTemporaryFile(dir=path.parent, prefix='.transfer-', delete=False) as target:
        temporary = Path(target.name)
        try:
            write(target)
            target.flush()
            os.fsync(target.fileno())
            if exclusive:
                try:
                    os.link(temporary, path)
                except FileExistsError:
                    pass
            else:
                os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def copy_cipher(source, target, cipher, size, *, encrypting):
    digest = sha256()
    remaining = size
    while remaining:
        contents = source.read(min(CHUNK_BYTES, remaining))
        if not contents:
            raise StopRun('PRIVATE_ARCHIVE_SIZE_MISMATCH')
        remaining -= len(contents)
        result = cipher.update(contents)
        digest.update(contents if encrypting else result)
        target.write(result)
    target.write(cipher.finalize())
    return digest.hexdigest()


def seal_file(source, destination, spec, sender, key, nonce, context):
    if source.stat().st_size != spec.size:
        raise StopRun('PRIVATE_ARCHIVE_SIZE_MISMATCH')

    def write(target):
        cipher = Cipher(algorithms.AES(key), modes.GCM(nonce)).encryptor()
        cipher.authenticate_additional_data(context)
        target.write(sender + nonce)
        with source.open('rb') as stream:
            if copy_cipher(stream, target, cipher, spec.size, encrypting=True) != spec.sha256 or stream.read(1):
                raise StopRun('PRIVATE_ARCHIVE_CHECKSUM_MISMATCH')
        target.write(cipher.tag)

    atomic_file(destination, write, exclusive=True)


def unseal_file(source, destination, spec, key_for, context):
    if source.stat().st_size != spec.sealed_size:
        raise StopRun('PRIVATE_ARCHIVE_SIZE_MISMATCH')

    def write(target):
        with source.open('rb') as stream:
            sender, nonce = stream.read(32), stream.read(12)
            stream.seek(-16, os.SEEK_END)
            cipher = Cipher(algorithms.AES(key_for(sender)), modes.GCM(nonce, stream.read(16))).decryptor()
            cipher.authenticate_additional_data(context)
            stream.seek(44)
            if copy_cipher(stream, target, cipher, spec.size, encrypting=False) != spec.sha256:
                raise StopRun('PRIVATE_ARCHIVE_CHECKSUM_MISMATCH')

    atomic_file(destination, write)


def checkpoint_size(path, size):
    """Discard an incomplete trailing block left by an interrupted write."""
    if not path.exists():
        return 0
    received = path.stat().st_size
    if received > size:
        raise StopRun('PRIVATE_CHECKPOINT_SIZE_INVALID')
    complete = received if received == size else received - received % CHUNK_BYTES
    if complete != received:
        with path.open('r+b') as stream:
            stream.truncate(complete)
    return complete


def write_block(path, offset, data):
    mode = os.O_WRONLY | os.O_CREAT | os.O_APPEND
    with os.fdopen(os.open(path, mode, 0o600), 'ab') as stream:
        if stream.tell() != offset:
            raise StopRun('PRIVATE_CHECKPOINT_OFFSET_INVALID')
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
