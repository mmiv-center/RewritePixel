import os,sys
# chunk.py <src dir> <dst dir> <max files>: group the files by their parent directory (series) into chunks of hard links
src,dst,mx=sys.argv[1],sys.argv[2],int(sys.argv[3])
groups={}
for r,_,fs in os.walk(src):
    fs=[f for f in fs if not f.startswith(".") and f!="LICENSE"]
    if fs: groups[r]=fs
chunks=[[]];
for r in sorted(groups):
    fs=sorted(groups[r])
    for i in range(0,len(fs),mx):
        part=fs[i:i+mx]
        if len(chunks[-1])+len(part)>mx: chunks.append([])
        chunks[-1]+= [(r,f) for f in part]
for i,c in enumerate(chunks):
    for r,f in c:
        rel=os.path.relpath(os.path.join(r,f),src); d=os.path.join(dst,f"c{i:03d}",rel)
        os.makedirs(os.path.dirname(d),exist_ok=True)
        if not os.path.exists(d): os.link(os.path.join(r,f),d)
print(src, len(chunks), "chunks", sum(len(c) for c in chunks), "files")
