from hashlib import sha256

def content_sha256(document: bytes) -> str:
    if type(document) is not bytes:
        raise TypeError('document must be bytes')
    return sha256(document).hexdigest()
