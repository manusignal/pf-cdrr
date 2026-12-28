"""Capture only the windows of one process, composited over nothing else."""
import ctypes as C, os, time
from PIL import Image
CG=C.CDLL('/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics'); CF=C.CDLL('/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation')
class R(C.Structure): _fields_=[(k,C.c_double) for k in 'xywh']
V=C.c_void_p
def sig(f,r,*a): f.restype=r; f.argtypes=a
sig(CG.CGWindowListCopyWindowInfo,V,C.c_uint32,C.c_uint32); sig(CF.CFArrayGetCount,C.c_long,V); sig(CF.CFArrayGetValueAtIndex,V,V,C.c_long); sig(CF.CFDictionaryGetValue,V,V,V)
sig(CF.CFStringCreateWithCString,V,V,C.c_char_p,C.c_uint32); sig(CF.CFNumberGetValue,C.c_bool,V,C.c_int,V); sig(CG.CGRectMakeWithDictionaryRepresentation,C.c_bool,V,C.POINTER(R)); sig(CF.CFRelease,None,V)
sig(CF.CFArrayCreate,V,V,C.POINTER(V),C.c_long,V); sig(CG.CGWindowListCreateImageFromArray,V,R,V,C.c_uint32)
for n in ('Width','Height','BytesPerRow'): sig(getattr(CG,'CGImageGet'+n),C.c_size_t,V)
sig(CG.CGImageGetDataProvider,V,V); sig(CG.CGDataProviderCopyData,V,V); sig(CF.CFDataGetBytePtr,V,V); sig(CF.CFDataGetLength,C.c_long,V); sig(CG.CGImageRelease,None,V)
S=lambda s: CF.CFStringCreateWithCString(None,s.encode(),0x08000100); K={k:S(k) for k in('kCGWindowOwnerPID','kCGWindowNumber','kCGWindowBounds','kCGWindowLayer')}
def num(d,k): v=C.c_longlong(); CF.CFNumberGetValue(CF.CFDictionaryGetValue(d,K[k]),4,C.byref(v)); return v.value
def windows(pid):
    a=CG.CGWindowListCopyWindowInfo(1,0); out=[]
    for i in range(CF.CFArrayGetCount(a)):
        d=CF.CFArrayGetValueAtIndex(a,i)
        if num(d,'kCGWindowOwnerPID')==pid:
            r=R(); CG.CGRectMakeWithDictionaryRepresentation(CF.CFDictionaryGetValue(d,K['kCGWindowBounds']),C.byref(r)); out.append((num(d,'kCGWindowNumber'),(r.x,r.y,r.w,r.h),num(d,'kCGWindowLayer')))
    CF.CFRelease(a); return out
def one(wid):
    arr=CF.CFArrayCreate(None,(V*1)(wid),1,None); im=CG.CGWindowListCreateImageFromArray(R(float('inf'),float('inf'),0,0),arr,1|8); CF.CFRelease(arr)
    if not im: return None
    iw,ih,b=CG.CGImageGetWidth(im),CG.CGImageGetHeight(im),CG.CGImageGetBytesPerRow(im); d=CG.CGDataProviderCopyData(CG.CGImageGetDataProvider(im)); raw=C.string_at(CF.CFDataGetBytePtr(d),CF.CFDataGetLength(d)); CF.CFRelease(d); CG.CGImageRelease(im)
    return Image.frombuffer('RGBA',(iw,ih),raw,'raw','BGRA',b,1)
def grab(pid,rect):
    """Each window alone, pasted back to front. Nothing from other programs can appear."""
    out=Image.new('RGBA',(int(rect[2]),int(rect[3])),(32,36,42,255))
    for wid,b,layer in reversed(windows(pid)):
        im=one(wid) if layer<20 and b[2]>40 else None
        if im: out.paste(im,(int(b[0]-rect[0]),int(b[1]-rect[1])),im)
    return out
def ask(code,wait=60):
    W='/private/tmp/routedemo'
    try: os.remove(W+'/res.txt')
    except FileNotFoundError: pass
    open(W+'/cmd.tmp','w').write(code); os.replace(W+'/cmd.tmp',W+'/cmd.py'); e=time.time()+wait
    while time.time()<e:
        if os.path.exists(W+'/res.txt'): return open(W+'/res.txt').read()
        time.sleep(.03)
    return 'TIMEOUT'
