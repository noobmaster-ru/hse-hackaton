"""Checks exact inputs and accepts equivalent correct outputs, independent of model checkers."""
import math
from collections import Counter

def require(ok):
    if not ok:
        raise ValueError("outside statement")

def inputs(task, data):
    lines=data.splitlines()
    flat=data.split()
    n=int(flat[0])
    if task=="1":
        require(0<=n<=10**6 and len(lines)>=2 and len(lines[0].split())==1)
        a=list(map(int,lines[1].split()))
        require(not any(s.strip() for s in lines[2:]) and n==len(a) and all(abs(x)<=10**9 for x in a))
        return a
    if task=="2":
        require(3<=n<=1200 and len(flat)==1+2*n)
        xy=list(zip(map(int,flat[1::2]),map(int,flat[2::2])))
        require(len(set(xy))==n and all(max(map(abs,p))<=10000 for p in xy))
        return xy
    if task=="3":
        require(0<=n<=100000)
        if n==0:
            require(len(flat)==1)
            return
        require(len(flat)==2+n*5)
        root=int(flat[1]); graph={}
        for i in range(2,len(flat),5):
            a,k,l,r,c=flat[i:i+5]
            int(k); a=int(a)
            require(a not in graph and 1<=a<=n and c in (b'B',b'R'))
            graph[a]=[int(x) for x in (l,r) if x!=b'null']
        visit=[root]; seen=set()
        while visit:
            u=visit.pop()
            require(u in graph and u not in seen)
            seen.add(u);visit.extend(graph[u])
        require(len(seen)==n)
    if task=="4":
        w,l=map(int,flat[1:3]); require(1<=n<=100000 and 1<=w<=10000 and 1<=l<=10000 and len(flat)==3+6*n)
        blocks=[tuple(map(int,flat[i:i+6])) for i in range(3,len(flat),6)]
        for x,y,z,X,Y,Z in blocks:
            require(0<=x<X<=w and 0<=y<Y<=l and 0<=z<Z<=10**9)
        def events(axis):
            return sorted((b[axis+3*end],1-end,i) for i,b in enumerate(blocks) for end in (0,1))
        def pairs(ev):
            active=cost=0
            for _,start,_ in ev:
                if start:cost+=active;active+=1
                else:active-=1
            return cost
        e=min((events(k) for k in range(3)),key=pairs)
        if pairs(e)>3000000:
            raise OverflowError("intersection check exceeds work limit")
        active=set()
        for _,start,i in e:
            if not start:
                active.remove(i);continue
            b=blocks[i]
            for j in active:
                c=blocks[j]
                require(any(b[k]>=c[k+3] or c[k]>=b[k+3] for k in range(3)))
            active.add(i)
        return w,l,blocks
    if task=="5":
        require(1<=n<=10000)
        pos=1; total=0
        for _ in range(n):
            sz=int(flat[pos]);pos+=1;total+=sz
            require(2<=sz<=200000 and pos+sz<=len(flat) and all(0<=int(s)<2**18 for s in flat[pos:pos+sz]))
            pos+=sz
        require(pos==len(flat) and total<=200000)

def accepts(task,parsed,ref,actual):
    try:
        a=actual.split(); r=ref.split()
        if task=="1":
            return list(map(int,a))==sorted(parsed)
        if task=="2":
            power=float(a[0]);colors=list(map(int,a[1:]));xy=parsed
            if len(colors)!=len(xy) or not set(colors)<={1,2} or not math.isfinite(power) or abs(power-float(r[0]))>1e-6:return False
            threshold=max(0,2*power-2e-6)**2
            return all(colors[i]!=colors[j] or (x-xx)**2+(y-yy)**2>=threshold for i,(x,y) in enumerate(xy) for j,(xx,yy) in enumerate(xy[:i]))
        if task=="4":
            if r[0]==b'NO':return a==[b'NO']
            w,l,blocks=parsed
            if len(a)<2 or a[0]!=b'YES' or int(a[1])!=int(r[1]):return False
            ids=list(map(int,a[2:]))
            if len(ids)!=int(r[1]) or not ids or len(set(ids))!=len(ids) or min(ids)<1 or max(ids)>len(blocks):return False
            chosen=[blocks[i-1] for i in ids]
            return max(b[2] for b in chosen)<min(b[5] for b in chosen) and sum((b[3]-b[0])*(b[4]-b[1]) for b in chosen)==w*l
        return a==r
    except (ValueError,IndexError,OverflowError):
        return False
