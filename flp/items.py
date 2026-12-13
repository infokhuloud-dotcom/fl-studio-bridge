import sys,struct,glob,os
sys.path.insert(0,os.path.dirname(__file__))
from dump import events
for f in sys.argv[1:]:
    try:
        b=open(f,"rb").read(); h,ev=events(b)
    except Exception as e:
        print("FAIL",f,e); continue
    ver=[d for o,e,d in ev if e==199]
    chans={}; cur=None; ctype={}
    for o,e,d in ev:
        if e==64: cur=int.from_bytes(d,"little")
        if e==21 and cur is not None: ctype[cur]=d[0]
        if e==196 and cur is not None: chans[cur]=d.decode("utf-16-le").rstrip("\0")
    items=[d for o,e,d in ev if e==233]
    print("==",os.path.basename(f),ver[0][:12] if ver else "?",h,"chans",ctype)
    for d in items:
        sz=88 if len(d)%88==0 else (60 if len(d)%60==0 else 32)
        for i in range(0,len(d),sz):
            it=d[i:i+sz]
            pos,base,idx,ln,trk=struct.unpack_from("<IHHIH",it,0)
            so,eo=struct.unpack_from("<ff",it,24)
            if idx<base and base==20480 or base==20480 and idx<20480:
                print(" pos",pos,"idx",idx,"len",ln,"trk",499-trk,"so %.1f eo %.1f"%(so,eo),it[14:24].hex(),"|",it[32:].hex(), os.path.basename(chans.get(idx,"")) )
