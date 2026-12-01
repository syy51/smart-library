
import hashlib, secrets, time, re, sqlite3
from flask import Blueprint, request, jsonify, session, abort, render_template, redirect, flash
from werkzeug.security import generate_password_hash, check_password_hash

def install_v4(app, db, today, attempt, audit, apply, page):
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        cols={r[1] for r in c.execute("PRAGMA table_info(admins)")}
        if "active" not in cols: c.execute("ALTER TABLE admins ADD COLUMN active INTEGER NOT NULL DEFAULT 1")
        if "auth_epoch" not in cols: c.execute("ALTER TABLE admins ADD COLUMN auth_epoch INTEGER NOT NULL DEFAULT 0")
        c.execute("""CREATE TABLE IF NOT EXISTS mobile_tokens(
            digest TEXT PRIMARY KEY, username TEXT NOT NULL REFERENCES reader_accounts(username) ON DELETE CASCADE,
            expires REAL NOT NULL)""")
    bp=Blueprint("mobile_api",__name__,url_prefix="/api/v4")
    def fail(msg,status=400): return jsonify(ok=False,message=msg),status
    def data(): return request.form
    def digest(s): return hashlib.sha256(s.encode()).hexdigest()
    def identity():
        auth=request.headers.get("Authorization","")
        if not re.fullmatch(r"Bearer [A-Za-z0-9_-]{43}",auth): return None
        with db() as c:
            return c.execute("""SELECT a.username,a.reader_id,r.name FROM mobile_tokens t
              JOIN reader_accounts a USING(username) JOIN readers r USING(reader_id)
              WHERE t.digest=? AND t.expires>? AND a.active=1""",(digest(auth[7:]),time.time())).fetchone()
    def record(c,u,action,detail=""):
        from datetime import datetime,timezone
        c.execute("INSERT INTO audit(actor,action,detail,created) VALUES(?,?,?,?)",
                  ("reader:"+u,action,str(detail)[:250],datetime.now(timezone.utc).isoformat(timespec="seconds")))
    @bp.get("/books")
    def books():
        q=request.args.get("q","")[:200]; cat=request.args.get("category","")[:100]
        try: p=max(1,min(10000,int(request.args.get("page",1))))
        except ValueError: return fail("页码错误")
        where="(title LIKE ? OR author LIKE ? OR isbn LIKE ?) AND (?='' OR category=?)"
        params=("%"+q+"%",)*3+(cat,cat)
        with db() as c:
            n=c.execute("SELECT COUNT(*) FROM books WHERE "+where,params).fetchone()[0]
            rows=c.execute("SELECT * FROM books WHERE "+where+" ORDER BY book_id DESC LIMIT 24 OFFSET ?",params+((p-1)*24,)).fetchall()
            cats=[r[0] for r in c.execute("SELECT DISTINCT category FROM books ORDER BY category")]
            stats=list(c.execute("SELECT COUNT(*),COALESCE(SUM(total),0),COALESCE(SUM(stock),0) FROM books").fetchone())
            rec=c.execute("SELECT b.* FROM books b LEFT JOIN loans l USING(book_id) WHERE b.stock>0 GROUP BY b.book_id ORDER BY COUNT(l.loan_id) DESC,b.book_id DESC LIMIT 4").fetchall()
        return jsonify(ok=True,books=[dict(r) for r in rows],categories=cats,stats=stats,recommended=[dict(r) for r in rec],page=p,pages=max(1,(n+23)//24))
    @bp.get("/books/<int:i>")
    def book(i):
        with db() as c: r=c.execute("SELECT * FROM books WHERE book_id=?",(i,)).fetchone()
        return jsonify(ok=True,book=dict(r)) if r else fail("图书不存在",404)
    @bp.post("/register")
    def register():
        d=data(); u=d.get("username","").strip(); pw=d.get("password",""); name=d.get("name","").strip()
        if not re.fullmatch(r"[A-Za-z0-9_]{4,32}",u) or u.lower()=="admin" or not 12<=len(pw)<=256 or pw!=d.get("confirm") or not 1<=len(name)<=60: return fail("请检查姓名、用户名及两次密码（至少12字符）")
        with db() as c:
            c.execute("BEGIN IMMEDIATE")
            if not attempt(c,"reg:"+(request.remote_addr or "unknown"),5,3600): return fail("注册次数过多",429)
        try:
            with db() as c:
                c.execute("BEGIN IMMEDIATE")
                if c.execute("SELECT 1 FROM reader_accounts WHERE username=?",(u,)).fetchone(): return fail("用户名已存在",409)
                i=c.execute("INSERT INTO readers(name,phone) VALUES(?,?)",(name,"SELF-"+u)).lastrowid
                c.execute("INSERT INTO reader_accounts(username,password_hash,reader_id) VALUES(?,?,?)",(u,generate_password_hash(pw),i))
                record(c,u,"小程序注册",i)
        except sqlite3.IntegrityError: return fail("账号冲突",409)
        return jsonify(ok=True)
    @bp.post("/login")
    def login():
        u=data().get("username","").strip(); pw=data().get("password","")
        if not 1<=len(u)<=64 or not 1<=len(pw)<=256: return fail("账号或密码错误",401)
        with db() as c:
            c.execute("BEGIN IMMEDIATE")
            key="login:"+(request.remote_addr or "unknown")
            if not attempt(c,key,8,600): return fail("尝试过多，请稍后重试",429)
            a=c.execute("SELECT * FROM reader_accounts WHERE username=?",(u,)).fetchone()
            if not a or not a["active"] or not check_password_hash(a["password_hash"],pw): return fail("账号或密码错误",401)
            token=secrets.token_urlsafe(32)
            c.execute("DELETE FROM mobile_tokens WHERE expires<=?",(time.time(),))
            c.execute("INSERT INTO mobile_tokens VALUES(?,?,?)",(digest(token),u,time.time()+8*3600))
            c.execute("DELETE FROM login_attempts WHERE ip=?",(key,))
            record(c,u,"小程序登录")
        return jsonify(ok=True,token=token,username=u)
    @bp.post("/logout")
    def logout():
        a=identity()
        if a:
            with db() as c: c.execute("DELETE FROM mobile_tokens WHERE digest=?",(digest(request.headers["Authorization"][7:]),))
        return jsonify(ok=True)
    @bp.get("/me")
    def me():
        a=identity()
        if not a: return fail("请登录",401)
        with db() as c:
            loans=c.execute("SELECT l.*,b.title FROM loans l JOIN books b USING(book_id) WHERE reader_id=? ORDER BY loan_id DESC",(a["reader_id"],)).fetchall()
            apps=c.execute("SELECT a.*,b.title FROM applications a JOIN books b USING(book_id) WHERE a.reader_id=? ORDER BY id DESC",(a["reader_id"],)).fetchall()
        return jsonify(ok=True,user=a["username"],name=a["name"],today=today().isoformat(),loans=[dict(r) for r in loans],applications=[dict(r) for r in apps])
    @bp.post("/apply")
    def mobile_apply():
        a=identity()
        if not a: return fail("请登录",401)
        # Existing apply() uses request.form and session. Use a temporary reader
        # identity and restore the original browser session even on failure.
        old=dict(session)
        try:
            session.clear()
            session.update(role="reader",user=a["username"],reader_id=a["reader_id"])
            apply()
            messages=session.get("_flashes",[])
            msg=messages[-1][1] if messages else "未确认操作结果"
            return jsonify(ok=True,message=msg) if msg=="操作成功" else fail(msg)
        finally:
            session.clear(); session.update(old)
    app.register_blueprint(bp)

    @app.route("/admin/accounts",methods=["GET","POST"])
    def admin_accounts():
        if session.get("role")!="admin" or session.get("user")!="admin": abort(403)
        if request.method=="POST":
            u=request.form.get("username","").strip(); action=request.form.get("action")
            pw=request.form.get("password","")
            try:
                if not re.fullmatch(r"[A-Za-z0-9_]{4,32}",u) or u.lower()=="admin": raise ValueError("不能修改超级管理员；账号须为4–32位字母数字或下划线")
                with db() as c:
                    c.execute("BEGIN IMMEDIATE")
                    if action in ("create","reset"):
                        if not 12<=len(pw)<=256 or pw!=request.form.get("confirm"): raise ValueError("密码至少12字符且两次一致")
                        if action=="create":
                            c.execute("INSERT INTO admins(username,password_hash) VALUES(?,?)",(u,generate_password_hash(pw)))
                        elif not c.execute("UPDATE admins SET password_hash=?,auth_epoch=auth_epoch+1 WHERE username=?",(generate_password_hash(pw),u)).rowcount: raise ValueError("账号不存在")
                    elif action=="toggle":
                        if not c.execute("UPDATE admins SET active=1-active,auth_epoch=auth_epoch+1 WHERE username=?",(u,)).rowcount: raise ValueError("账号不存在")
                    else: raise ValueError("未知操作")
                    audit(c,"管理员账号:"+action,u)
                flash("操作成功")
            except (ValueError,sqlite3.IntegrityError) as e:
                flash(str(e) if isinstance(e,ValueError) else "账号已存在")
            return redirect("/admin/accounts")
        with db() as c: accounts=c.execute("SELECT username,active FROM admins ORDER BY username").fetchall()
        return render_template("admins_v4.html",accounts=accounts)
