import json
import pytest
from fastapi.testclient import TestClient
from quickmatch.engine import DEFAULT, SHOPS, parse_goal, run_market, match, package_ok
from quickmatch.server import app

def test_extract():
    b=parse_goal(DEFAULT)
    assert (b.ceiling,b.days,b.years)==(44999,5,2)
    assert parse_goal("Laptop ₹45k, two-year warranty, delivery in five days").ceiling==45000

@pytest.mark.parametrize("q",["X","buy a laptop for ₹32,000","laptop ₹35,000 within 5 days and 1 year warranty or 2 years","laptop ₹40,000 within 0 days and 1 year warranty"])
def test_ambiguous(q):
    with pytest.raises(ValueError):
        parse_goal(q)

def test_non_greedy():
    rows=[dict(id=b+s,buyer=b,seller=s,price=p,status="deal",rounds=2) for b,s,p in [('A','X',2),('A','Y',4),('B','X',3)]]
    assert match(rows)==["AY","BX"]
    rows.append(dict(id="BY",buyer="B",seller="Y",price=4,status="deal",rounds=3))
    assert match(rows)==["AX","BY"]

def test_bounds():
    b=parse_goal(DEFAULT)
    assert package_ok(b,SHOPS[1],dict(Delivery="5 days",Warranty="2 years"))
    for x in [{"Delivery":"5 days"},{"Delivery":"6 days","Warranty":"2 years"},{"Delivery":"5 days","Warranty":"1 year"},{"Delivery":"soon","Warranty":"2 years"}]:
        assert not package_ok(b,SHOPS[1],x)

def test_one_and_no_deal():
    b=parse_goal(DEFAULT)
    assert run_market(b,"single",1,"mock")['selected']==["You-Orbit"]
    assert run_market(b,"single",0,"mock")['selected']==[]
    assert run_market(parse_goal(DEFAULT.replace("45,000","32,000")),"single",1,"mock")['selected']==[]

def test_stream():
    with TestClient(app) as c:
        assert c.get("/").status_code==200
        assert c.post("/run",json={"goal":DEFAULT}).status_code==403
        res=c.post("/run",json={"goal":DEFAULT},headers={"X-TruNego-Demo":"1"})
        events=[json.loads(x) for x in res.text.splitlines()]
        assert any(e["type"]=="turn" for e in events)
        end=events[-1]
        assert len(end["rows"])==9 and len(end["selected"])==3
        assert len({r["seller"] for r in end["rows"] if r["id"] in end["selected"]})==3
        for k in ('ceiling','seller_limit','buyer_limit','briefs','zopa','nash_point','floor','fairness_score','API_KEY'):
            assert '"'+k+'"' not in res.text
        assert end["provider"]=="mock"

def test_reject_unsupported_seller_offer():
    from quickmatch.engine import valid_turn
    b,s=parse_goal(DEFAULT),SHOPS[1]
    offer=dict(role='seller',offer=44500,action='offer',terms=dict(Delivery='2 days',Warranty='2 years'))
    assert not valid_turn(offer,b,s)
    offer['terms']['Delivery']='5 days'
    assert valid_turn(offer,b,s)
    offer['offer']=20000
    assert not valid_turn(offer,b,s)
