"""Offline paper replay. Python 3. Run python replay.py desk_research_20261204.zip
Bars are UTC minute start, open, high, low, close, USD volume. One entry per mint per strategy.
"""
import json,zipfile,sys,statistics as st,csv,datetime as dt
def signals(w):
    # 11 completed consecutive minutes
    t,o,h,l,c,v=w[-1]
    prev=w[:-1]
    high=max(b[2] for b in prev)
    low=min(b[3] for b in prev)
    med=st.median(b[5] for b in prev)
    if min(b[5] for b in w)<=0 or v<1000 or med<500 or c<=o:return []
    names=[]
    if c>high and v>=1.5*med and c/o<1.20:names.append('breakout')
    if l<low<c and c>=l*1.08 and v>=med:names.append('reclaim')
    if w[5][4]>w[0][1]*1.15 and .75<=c/high<=.90 and c>w[-2][2]:names.append('pullback')
    return names

def run(b,i,delay):
    # wait one or two complete minutes after signal, then fill at open
    j=i+1+delay
    if j>=len(b) or b[j][0]!=b[i][0]+60*(delay+1):return None
    p=b[j][1]
    if p<b[i][4]*.95 or p>b[i][4]*1.05:return None
    peak=p
    for k in range(j,j+15):
        if k>=len(b) or b[k][0]!=b[j][0]+60*(k-j):return 0,'gap'
        c=b[k][4];peak=max(peak,c)
        reason='stop' if c<=p*.88 else 'trail' if peak>=p*1.20 and c<=peak*.90 else 'time' if k==j+14 else ''
        if reason:
            x=k+1+delay
            if x>=len(b) or b[x][0]!=b[k][0]+60*(delay+1):return 0,'gap'
            return min(b[x][1],c*1.05)/p,reason

def main(path):
    z=zipfile.ZipFile(path)
    info={a['mint']:a for a in json.loads(z.read('mc400k/mc400k_export.json'))['cands']}
    rows=[]
    for f in z.namelist():
        if not f.startswith('mc400k/bars/') or not f.endswith('.json'):continue
        m=f.split('/')[-1][:-5]
        if m not in info:continue
        a=info[m];start=float(a['migrated_at'])
        b=json.loads(z.read(f))['bars']
        seen=set()
        for i in range(10,len(b)):
            t=b[i][0]
            if t-600<max(start,float(a['first_seen'] or start)) or t-start>3600:continue
            w=b[i-10:i+1]
            if any(y[0]-x[0]!=60 for x,y in zip(w,w[1:])):continue
            for s in signals(w):
                if s in seen:continue
                seen.add(s)
                for d in (1,2):
                    result=run(b,i,d)
                    if result:
                        r,why=result
                        rows.append([s,'early' if t<1795996800 else 'late',m,t,d,why,r,10*(r*.975/1.025-1),10*(r*.95/1.05-1)])
    with open('ledger.csv','w') as out:
        c=csv.writer(out);c.writerow('rule period mint signal_bar delay_minutes exit gross_multiple net_025 net_05'.split());c.writerows(rows)
    for key in sorted(set((x[0],x[1],x[4]) for x in rows)):
        g=[x for x in rows if (x[0],x[1],x[4])==key]
        print(*key,len(g),sum(x[5]=='gap' for x in g),sum(x[-2]>0 for x in g),*[round(sum(x[i] for x in g),2) for i in (-2,-1)])
if __name__=='__main__':main(sys.argv[1])
