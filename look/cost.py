import pytest, test_look as t
from collections import Counter
types=t.types
def test_cost(types):
    for text in ("hello","two","child"):
        s,d=t.build(text,close=False); s.run(); 
        s2,d2=t.build(text,close=False)
        # boot first: take the message away, run, then give it
        own=s2.incoming[s2.e.dual]; s2.incoming[s2.e.dual]=own-own; s2.run(); n0=len(s2.journal); s2.incoming[s2.e.dual]=own; s2.run()
        j=s2.journal[n0:]
        for who in ("agent",None):
            k=[x for x in j if who is None or x[0]==who]
            print(text, who or "all executors", "activations", len({x[1] for x in k}), "commits", len(k), "of them empty", sum(not x[2] for x in k))
