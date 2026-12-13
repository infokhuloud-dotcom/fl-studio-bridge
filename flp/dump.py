import struct, sys
def events(b):
    assert b[:4]==b"FLhd"
    hl=struct.unpack("<I",b[4:8])[0]
    fmt,nch,ppq=struct.unpack("<hHH",b[8:14])
    p=8+hl
    assert b[p:p+4]==b"FLdt"
    dl=struct.unpack("<I",b[p+4:p+8])[0]; p+=8
    end=p+dl
    out=[]
    while p<end:
        eid=b[p]; start=p; p+=1
        if eid<64: d=b[p:p+1]; p+=1
        elif eid<128: d=b[p:p+2]; p+=2
        elif eid==172: d=b[p:p+3]; p+=3
        elif eid<192: d=b[p:p+4]; p+=4
        else:
            n=0;sh=0
            while True:
                c=b[p];p+=1;n|=(c&0x7f)<<sh;sh+=7
                if not c&0x80: break
            d=b[p:p+n]; p+=n
        out.append((start,eid,d))
    return (fmt,nch,ppq),out
if __name__=="__main__":
    b=open(sys.argv[1],"rb").read()
    h,ev=events(b); print(h,len(ev))
    for off,e,d in ev:
        if e<192: v=int.from_bytes(d,"little"); print(f"{off:6d} {e:3d} = {v} (0x{v:x})")
        else:
            s=""
            try:
                t=d.decode("utf-16-le")
                if all(c.isprintable() or c=="\0" for c in t) and len(d)%2==0 and len(d)<400: s=repr(t)
            except: pass
            print(f"{off:6d} {e:3d} [{len(d)}] {s or d[:64].hex()}")
