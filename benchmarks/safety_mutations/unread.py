"""Name-based: which declared dataclass fields does no python_arm code read as an attribute?"""
import ast,sys; sys.path.insert(0,'.')
from mistakes import MISTAKES,HARMLESS
F=['python_arm/rules.py','python_arm/host.py']; src={f:open(f).read() for f in F+['common/world.py']}
def unread(s):
    fields=set(); read=set()
    for f,t in s.items():
        for c in ast.walk(ast.parse(t)):
            if isinstance(c,ast.ClassDef) and any('dataclass' in ast.unparse(d) for d in c.decorator_list):
                fields|={x.target.id for x in c.body if isinstance(x,ast.AnnAssign)}
            if f in F and isinstance(c,ast.Attribute) and isinstance(c.ctx,ast.Load): read.add(c.attr)
    return fields-read
base=unread(src); print('baseline unread',base)
for g in (MISTAKES,HARMLESS):
    out={}
    for i,e in g.items():
        s=dict(src)
        for f,a,b in e['python']: s[f]=s[f].replace(a,b)
        if u:=unread(s)-base: out[i]=u
    print(len(out),out)
import json
R={r['id']:r for r in json.load(open('results.json'))['rows'] if r['arm']=='python+'}
ids=[f'M{i:02}' for i in range(1,33)]; got=[i for i in ids if i in {k for k in MISTAKES if (lambda s:unread(s)-base)({**src,**{f:__import__('functools').reduce(lambda t,x:t.replace(x[1],x[2]) if x[0]==f else t,MISTAKES[k]['python'],src[f]) for f in F}})}]
for n,g in (('new',0),('edit',1)): 
    m=[i for i in ids if not(i in got or not R[i]['harm'] or R[i]['failed']['everyday'] or(g and R[i]['gate_unclear']))]; print('python+ with it, everyday,',n,32-len(m),m)
