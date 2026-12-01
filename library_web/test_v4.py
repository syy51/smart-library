from pathlib import Path
import tempfile, shutil, sys, os
with tempfile.TemporaryDirectory() as t:
    root=Path(t)
    os.environ["LIBRARY_DB"]=str(root/"library.db")
    for f in ("app.py","api_v4.py"): shutil.copy(Path(__file__).parent/f,root/f)
    shutil.copytree(Path(__file__).parent/"templates",root/"templates")
    sys.path.insert(0,str(root))
    import app as m
    from werkzeug.security import generate_password_hash
    m.app.config.update(TESTING=True,SESSION_COOKIE_SECURE=False)
    pw="Test-Password-12345"
    with m.db() as c:
        c.execute("INSERT INTO admins(username,password_hash) VALUES(?,?)",("admin",generate_password_hash(pw)))
        c.execute("INSERT INTO books(title,author,total,stock) VALUES('测试图书','测试作者',2,2)")
    r=m.app.test_client()
    assert r.get("/api/v4/books").json["stats"]==[1,2,2]
    assert r.post("/api/v4/register",data=dict(username="reader01",name="测试",password=pw,confirm=pw)).json["ok"]
    token=r.post("/api/v4/login",data=dict(username="reader01",password=pw)).json["token"]
    h={"Authorization":"Bearer "+token}
    assert r.post("/api/v4/apply",data=dict(kind="borrow",id=1),headers=h).json["ok"]
    a=m.app.test_client(); a.get("/login")
    with a.session_transaction() as s: csrf=s["csrf"]
    a.post("/login",data=dict(csrf=csrf,kind="admin",username="admin",password=pw))
    a.get("/admin/accounts")
    with a.session_transaction() as s: csrf=s["csrf"]
    a.post("/admin/accounts",data=dict(csrf=csrf,action="create",username="admin02",password=pw,confirm=pw))
    a.post("/admin/action",data=dict(csrf=csrf,action="approve",tab="requests",id=1))
    assert r.get("/api/v4/books/1").json["book"]["stock"]==1
    assert r.get("/api/v4/me",headers=h).json["loans"][0]["title"]=="测试图书"
    assert r.post("/api/v4/apply",data=dict(kind="return",id=1),headers=h).json["ok"]
    a.post("/admin/action",data=dict(csrf=csrf,action="approve",tab="requests",id=2))
    assert r.get("/api/v4/books/1").json["book"]["stock"]==2
    b=m.app.test_client(); b.get("/login")
    with b.session_transaction() as s: csrf2=s["csrf"]
    b.post("/login",data=dict(csrf=csrf2,kind="admin",username="admin02",password=pw))
    assert b.get("/admin/accounts").status_code==403
    assert b.get("/manage").status_code==200
    assert r.post("/api/v4/logout",headers=h).json["ok"]
    assert r.get("/api/v4/me",headers=h).status_code==401
    print("V4 smoke test OK")
