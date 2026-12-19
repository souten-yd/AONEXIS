"""journal の写しから LLM の呼び出しを数える（読むだけ）。
使い方: python3 analyze_journal.py rec/web.journal
- httpx の行 = ControlDeck 本体が出した HTTP（ゲートウェイの転送も内部の直結も含む）
- uvicorn の行 = ゲートウェイの受け口に来た要求
内部の直結 = 管理ポートへの chat の数 − ゲートウェイが受けてローカルへ転送した数（受けた 200 − 外部へ出した数）
"""
import re,sys,collections
MANAGED=set(range(8090,8121))
out=collections.defaultdict(collections.Counter)   # day -> key -> n
rx_out=re.compile(r'^(\d{4}-\d\d-\d\d)T(\d\d:\d\d:\d\d).*HTTP Request: (POST|GET) (\S+) "HTTP/1.[01] (\d+)')
rx_in=re.compile(r'^(\d{4}-\d\d-\d\d)T.*"(POST|GET) (/api/v1/(?:llm|addon-runtime)\S*) HTTP/1.1" (\d+)')
for line in open(sys.argv[1],errors='replace'):
    m=rx_out.match(line)
    if m:
        day,_,meth,url,st=m.groups()
        mm=re.match(r'https?://([^/:]+)(?::(\d+))?(/\S*)?',url)
        host,port,path=mm.group(1),int(mm.group(2) or 0),(mm.group(3) or '')
        path=path.split('?')[0]
        if host in('127.0.0.1','localhost'):
            kind=None
            for k in('chat/completions/input_tokens','chat/completions','embeddings','rerank','tokenize','api/chat','api/generate','api/embed','completion'):
                if path.endswith(k): kind=k;break
            if kind and meth=='POST':
                cls='managed' if port in MANAGED else ('ephemeral' if port>=30000 else 'other')
                out[day][f'out {cls}:{port if cls!="ephemeral" else "*"} {kind} {st[0]}xx']+=1
        elif 'chat/completions' in path or 'embeddings' in path:
            out[day][f'out cloud {host} {st[0]}xx']+=1
        continue
    m=rx_in.match(line)
    if m:
        day,meth,path,st=m.groups()
        path=path.split('?')[0]
        path=re.sub(r'/models/[^/]+/load','/models/{m}/load',path)
        path=re.sub(r'/(jobs|leases|requests|holds|sessions)/[^/]+',r'/\1/{id}',path)
        if 'status' in path or path.endswith('/control'): continue
        out[day][f'in {meth} {path} {st}']+=1
tot=collections.Counter()
for d in sorted(out):
    for k,v in out[d].items(): tot[k]+=v
print('== 合計'); 
for k,v in sorted(tot.items(),key=lambda x:-x[1]): print(f'{v:7d} {k}')
print('== 日ごと（chat: 受け口 200 / 外部 / 管理ポート chat 2xx / 一時ポート chat）')
for d in sorted(out):
    c=out[d]
    inb=c.get('in POST /api/v1/llm/v1/chat/completions 200',0)
    cloud=sum(v for k,v in c.items() if k.startswith('out cloud') and k.endswith('2xx'))
    man=sum(v for k,v in c.items() if k.startswith('out managed') and ' chat/completions 2xx' in k)
    eph=sum(v for k,v in c.items() if k.startswith('out ephemeral') and ' chat/completions 2xx' in k)
    emb=sum(v for k,v in c.items() if ' embeddings ' in k)
    direct=man-(inb-cloud)
    print(d,f'in200={inb:6d} cloud={cloud:5d} managed_chat={man:6d} direct≈{direct:6d} ephemeral={eph:4d} embed={emb:5d}')
