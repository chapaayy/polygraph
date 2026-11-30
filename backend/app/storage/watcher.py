"""Linux inotify hints only. Overflow is real and forces a complete rescan."""
import ctypes,os,struct
from .host import _open_root
LIB=ctypes.CDLL(None,use_errno=True)
LIB.inotify_init1.argtypes=[ctypes.c_int];LIB.inotify_init1.restype=ctypes.c_int
LIB.inotify_add_watch.argtypes=[ctypes.c_int,ctypes.c_char_p,ctypes.c_uint32];LIB.inotify_add_watch.restype=ctypes.c_int
IN_CREATE=0x100
IN_DELETE=0x200
IN_MOVED_FROM=0x40
IN_MOVED_TO=0x80
IN_CLOSE_WRITE=0x8
IN_ATTRIB=0x4
IN_DELETE_SELF=0x400
IN_MOVE_SELF=0x800
IN_UNMOUNT=0x2000
IN_Q_OVERFLOW=0x4000
IN_IGNORED=0x8000
IN_ISDIR=0x40000000
IN_ONLYDIR=0x01000000
MASK=IN_CREATE|IN_DELETE|IN_MOVED_FROM|IN_MOVED_TO|IN_CLOSE_WRITE|IN_ATTRIB|IN_DELETE_SELF|IN_MOVE_SELF|IN_UNMOUNT
EVENT=struct.Struct("iIII")

class Watch:
    def __init__(self):
        self.fd=LIB.inotify_init1(os.O_NONBLOCK|os.O_CLOEXEC)
        if self.fd<0:raise OSError(ctypes.get_errno(),"inotify_init1")
        self.count=0
    def add(self,path):
        fd=_open_root(path)
        try:
            wd=LIB.inotify_add_watch(self.fd,os.fsencode(f"/proc/self/fd/{fd}"),MASK|IN_ONLYDIR)
            if wd<0:raise OSError(ctypes.get_errno(),"inotify_add_watch")
            self.count+=1
        finally:os.close(fd)
    def drain(self,limit=64):
        result={"events":0,"overflow":0,"rebuild":False,"backlog":False}
        for _ in range(limit):
            try:data=os.read(self.fd,65536)
            except BlockingIOError:return result
            if not data:return result
            pos=0
            while pos<len(data):
                wd,mask,cookie,n=EVENT.unpack_from(data,pos)
                pos+=EVENT.size+n
                if pos>len(data):raise RuntimeError("invalid inotify event")
                result["events"]+=1
                if mask&IN_Q_OVERFLOW:result["overflow"]+=1
                if mask&(IN_Q_OVERFLOW|IN_IGNORED|IN_UNMOUNT|IN_DELETE_SELF|IN_MOVE_SELF) or mask&IN_ISDIR and mask&(IN_CREATE|IN_MOVED_TO|IN_DELETE|IN_MOVED_FROM):
                    result["rebuild"]=True
        result["backlog"]=True
        return result
    def close(self):
        if self.fd>=0:os.close(self.fd);self.fd=-1
    def __enter__(self):return self
    def __exit__(self,*_):self.close()
