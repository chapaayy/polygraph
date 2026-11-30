"""Bootstrap administrator authentication; multi-user RBAC belongs to later stages."""
import base64
import hashlib
import hmac
import secrets
import time

def password_hash(password, salt=None):
    if not isinstance(password,str) or not 1<=len(password)<=256:
        raise ValueError("invalid password length")
    salt=salt or secrets.token_bytes(16)
    digest=hashlib.scrypt(password.encode(),salt=salt,n=2**14,r=8,p=1,dklen=32)
    return salt.hex()+":"+digest.hex()

def verify_password(password, encoded):
    try:
        salt,_=encoded.split(":",1)
        return hmac.compare_digest(password_hash(password,bytes.fromhex(salt)),encoded)
    except (ValueError,TypeError):
        return False

def issue_token(key, now=None):
    now=int(time.time()) if now is None else now
    payload=f"admin:{now+8*3600}:{secrets.token_hex(16)}"
    mac=hmac.new(key.encode(),payload.encode(),hashlib.sha256).hexdigest()
    return base64.urlsafe_b64encode(f"{payload}:{mac}".encode()).decode()

def valid_token(key, token, now=None):
    if not token or len(token)>256: return False
    try:
        role,expiry,nonce,mac=base64.b64decode(token,altchars=b"-_",validate=True).decode().split(":")
        expected=hmac.new(key.encode(),f"{role}:{expiry}:{nonce}".encode(),hashlib.sha256).hexdigest()
        now=int(time.time()) if now is None else now
        return role=="admin" and now<int(expiry)<=now+8*3600 and hmac.compare_digest(mac,expected)
    except (ValueError,UnicodeError):
        return False
