
import os, sqlite3, secrets, hmac, time
from pathlib import Path
from datetime import date, timedelta, datetime, timezone
from contextlib import contextmanager
from flask import Flask, render_template, request, redirect, url_for, session, abort, flash, send_file, Response
from werkzeug.security import generate_password_hash, check_password_hash

ROOT = Path(__file__).resolve().parent
DB = Path(os.environ.get("LIBRARY_DB", str(ROOT / "library.db"))).resolve()
app = Flask(__name__)

def secret():
    f = ROOT / ".session_key"
    if not f.exists():
        try:
            fd = os.open(f, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w") as out:
                out.write(secrets.token_hex(32))
        except FileExistsError:
            pass
    return f.read_text().strip()

app.config.update(SECRET_KEY=secret(), SESSION_COOKIE_HTTPONLY=True,
                  SESSION_COOKIE_SAMESITE="Lax", SESSION_COOKIE_SECURE=True,
                  MAX_CONTENT_LENGTH=2*1024*1024, PERMANENT_SESSION_LIFETIME=timedelta(hours=8))

@contextmanager
def db():
    c = sqlite3.connect(DB, timeout=10)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    try:
        with c:
            yield c
    finally:
        c.close()


import io, re, zipfile, hashlib
from xml.sax.saxutils import escape
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill
from PIL import Image

def today():
    return (datetime.now(timezone.utc)+timedelta(hours=8)).date()

def init():
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        statements = [
        """CREATE TABLE IF NOT EXISTS books(book_id INTEGER PRIMARY KEY,title TEXT NOT NULL,author TEXT NOT NULL,total INTEGER NOT NULL CHECK(total>=0),stock INTEGER NOT NULL CHECK(stock>=0 AND stock<=total))""",
        """CREATE TABLE IF NOT EXISTS readers(reader_id INTEGER PRIMARY KEY,name TEXT NOT NULL,phone TEXT NOT NULL)""",
        """CREATE TABLE IF NOT EXISTS loans(loan_id INTEGER PRIMARY KEY,book_id INTEGER NOT NULL REFERENCES books(book_id),reader_id INTEGER NOT NULL REFERENCES readers(reader_id),borrow_date TEXT NOT NULL,return_date TEXT)""",
        "CREATE TABLE IF NOT EXISTS admins(username TEXT PRIMARY KEY,password_hash TEXT NOT NULL)",
        "CREATE TABLE IF NOT EXISTS login_attempts(ip TEXT PRIMARY KEY,attempts INTEGER NOT NULL,started REAL NOT NULL)",
        """CREATE TABLE IF NOT EXISTS reader_accounts(username TEXT PRIMARY KEY,password_hash TEXT NOT NULL,reader_id INTEGER UNIQUE NOT NULL REFERENCES readers(reader_id),active INTEGER NOT NULL DEFAULT 1)""",
        """CREATE TABLE IF NOT EXISTS applications(id INTEGER PRIMARY KEY,reader_id INTEGER NOT NULL REFERENCES readers(reader_id),book_id INTEGER NOT NULL REFERENCES books(book_id),kind TEXT NOT NULL CHECK(kind IN ('borrow','reserve','renew','return')),loan_id INTEGER REFERENCES loans(loan_id),status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','approved','rejected','cancelled')),created TEXT NOT NULL,decided TEXT)""",
        """CREATE TABLE IF NOT EXISTS covers(book_id INTEGER PRIMARY KEY REFERENCES books(book_id) ON DELETE CASCADE,image BLOB NOT NULL)""",
        "CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY,actor TEXT NOT NULL,action TEXT NOT NULL,detail TEXT NOT NULL,created TEXT NOT NULL)",
        "CREATE INDEX IF NOT EXISTS ix_loans_reader ON loans(reader_id)",
        "CREATE INDEX IF NOT EXISTS ix_loans_book ON loans(book_id)",
        "CREATE INDEX IF NOT EXISTS ix_app_pending ON applications(status,book_id)"
        ]
        for s in statements: c.execute(s)
        for table,cols in {
            "books":{"category":"TEXT NOT NULL DEFAULT '未分类'","isbn":"TEXT NOT NULL DEFAULT ''","publisher":"TEXT NOT NULL DEFAULT ''","description":"TEXT NOT NULL DEFAULT ''"},
            "loans":{"due_date":"TEXT","renew_count":"INTEGER NOT NULL DEFAULT 0"}
        }.items():
            existing={r[1] for r in c.execute("PRAGMA table_info("+table+")")}
            for k,v in cols.items():
                if k not in existing: c.execute("ALTER TABLE "+table+" ADD COLUMN "+k+" "+v)
        # Legacy due dates are deliberately not inferred.
init()

def csrf():
    if "csrf" not in session: session["csrf"]=secrets.token_hex(32)
    return session["csrf"]
app.jinja_env.globals.update(csrf=csrf)

def role(): return session.get("role","guest")
def rid(): return session.get("reader_id")
def require(r):
    if role()!=r: abort(403)

@app.before_request
def protect():
    # Old V2 sessions do not grant V3 privileges.
    if role()=="admin":
        with db() as c:
            a=c.execute("SELECT active, auth_epoch FROM admins WHERE username=?",(session.get("user"),)).fetchone()
        if not a or not a["active"] or session.get("admin_epoch")!=a["auth_epoch"]: session.clear()
    if role()=="reader":
        with db() as c:
            a=c.execute("SELECT active FROM reader_accounts WHERE username=? AND reader_id=?",(session.get("user"),rid())).fetchone()
        if not a or not a[0]: session.clear()
    if request.method=="POST" and request.blueprint!="mobile_api":
        token=session.get("csrf","")
        if not token or not hmac.compare_digest(token,request.form.get("csrf","")): abort(400)

@app.after_request
def headers(r):
    r.headers["X-Content-Type-Options"]="nosniff"
    r.headers["X-Frame-Options"]="DENY"
    r.headers["Referrer-Policy"]="no-referrer"
    r.headers["Content-Security-Policy"]="default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self'; script-src 'none'; frame-ancestors 'none'; form-action 'self'; base-uri 'none'"
    r.headers["Cache-Control"]="no-store"
    if request.is_secure or app.config["SESSION_COOKIE_SECURE"]:
        r.headers["Strict-Transport-Security"]="max-age=31536000"
    return r

def field(n,limit=200,optional=False):
    v=request.form.get(n,"").strip()
    if len(v)>limit or (not v and not optional): raise ValueError("请检查字段："+n)
    return v
def number(n):
    v=int(field(n,12))
    if not 0<=v<=1000000: raise ValueError("数字超出范围")
    return v
def audit(c,action,detail=""):
    c.execute("INSERT INTO audit(actor,action,detail,created) VALUES(?,?,?,?)",
              (role()+":"+str(session.get("user","guest")),action,str(detail)[:250],datetime.now(timezone.utc).isoformat(timespec="seconds")))
def page(view,**kw):
    return render_template("v3.html",view=view,role=role(),user=session.get("user"),today=today().isoformat(),**kw)

def attempt(c,key,limit,window):
    now=time.time()
    c.execute("DELETE FROM login_attempts WHERE started<?",(now-3600,))
    row=c.execute("SELECT * FROM login_attempts WHERE ip=?",(key,)).fetchone()
    if row and now-row["started"]<window and row["attempts"]>=limit: return False
    if not row or now-row["started"]>=window:
        c.execute("INSERT INTO login_attempts VALUES(?,1,?) ON CONFLICT(ip) DO UPDATE SET attempts=1,started=excluded.started",(key,now))
    else: c.execute("UPDATE login_attempts SET attempts=attempts+1 WHERE ip=?",(key,))
    return True

@app.route("/login",methods=["GET","POST"])
def login():
    if request.method=="POST":
        user=request.form.get("username","").strip()[:64]
        pw=request.form.get("password","")
        kind=request.form.get("kind","admin")
        if kind not in ("admin","reader") or len(pw)>256: abort(400)
        with db() as c:
            c.execute("BEGIN IMMEDIATE")
            key="login:"+(request.remote_addr or "unknown")
            if not attempt(c,key,8,600): return "登录尝试过多，请稍后重试。",429
            table="admins" if kind=="admin" else "reader_accounts"
            row=c.execute("SELECT * FROM "+table+" WHERE username=?",(user,)).fetchone()
            if row and row["active"] and check_password_hash(row["password_hash"],pw):
                c.execute("DELETE FROM login_attempts WHERE ip=?",(key,))
                session.clear()
                session.update(role=kind,user=user)
                if kind=="reader": session["reader_id"]=row["reader_id"]
                else: session["admin_epoch"]=row["auth_epoch"]
                session.permanent=True
                audit(c,"登录")
                return redirect(url_for("dashboard" if kind=="admin" else "my"))
        flash("账号或密码错误，或账号已停用")
    return page("login")

@app.route("/register",methods=["GET","POST"])
def register():
    if role()!="guest": return redirect(url_for("home"))
    if request.method=="POST":
        try:
            username=field("username",32)
            if not re.fullmatch(r"[A-Za-z0-9_]{4,32}",username) or username.lower()=="admin": raise ValueError("用户名须为4–32位字母、数字或下划线")
            pw=field("password",256)
            if len(pw)<12 or pw!=request.form.get("confirm"): raise ValueError("密码至少12字符且两次一致")
            name=field("name",60)
            with db() as c:
                c.execute("BEGIN IMMEDIATE")
                allowed=attempt(c,"reg:"+(request.remote_addr or "unknown"),5,3600)
            if not allowed: return "注册次数过多，请稍后重试",429
            with db() as c:
                c.execute("BEGIN IMMEDIATE")
                if c.execute("SELECT 1 FROM reader_accounts WHERE username=?",(username,)).fetchone(): raise ValueError("用户名已存在")
                # A new account gets a new reader ID; never claim an existing person's record.
                i=c.execute("INSERT INTO readers(name,phone) VALUES(?,?)",(name,"SELF-"+username)).lastrowid
                c.execute("INSERT INTO reader_accounts(username,password_hash,reader_id) VALUES(?,?,?)",(username,generate_password_hash(pw),i))
                audit(c,"读者注册",i)
            flash("注册成功，请选择读者身份登录")
            return redirect(url_for("login"))
        except ValueError as e: flash(str(e))
        except sqlite3.IntegrityError: flash("用户名或读者信息冲突")
    return page("register")

@app.post("/logout")
def logout():
    session.clear()
    return redirect(url_for("home"))

@app.get("/")
def home():
    if request.args.get("tab") in ("readers","loans"):
        require("admin")
        return redirect(url_for("manage",tab=request.args["tab"]))
    q=request.args.get("q","").strip()[:200]; cat=request.args.get("category","")[:100]
    try: pg=max(1,min(10000,int(request.args.get("page","1"))))
    except ValueError: pg=1
    with db() as c:
        where="(title LIKE ? OR author LIKE ? OR isbn LIKE ?) AND (?='' OR category=?)"
        params=("%"+q+"%",)*3+(cat,cat)
        total=c.execute("SELECT COUNT(*) FROM books WHERE "+where,params).fetchone()[0]
        books=c.execute("SELECT * FROM books WHERE "+where+" ORDER BY book_id DESC LIMIT 24 OFFSET ?",params+((pg-1)*24,)).fetchall()
        cats=c.execute("SELECT DISTINCT category FROM books ORDER BY category").fetchall()
        stats=c.execute("SELECT COUNT(*),COALESCE(SUM(total),0),COALESCE(SUM(stock),0) FROM books").fetchone()
        rec=c.execute("""SELECT b.*,COUNT(l.loan_id) AS popularity FROM books b LEFT JOIN loans l ON b.book_id=l.book_id
          WHERE b.stock>0 GROUP BY b.book_id ORDER BY COUNT(l.loan_id) DESC,b.book_id DESC LIMIT 4""").fetchall()
        reason="按历史借阅次数与馆藏可用性推荐"
        if role()=="reader":
            personalized=c.execute("""SELECT b.*,COUNT(l.loan_id) AS score FROM books b JOIN books seen ON seen.category=b.category
              JOIN loans l ON l.book_id=seen.book_id AND l.reader_id=? WHERE b.stock>0 AND b.category!='未分类'
              AND NOT EXISTS(SELECT 1 FROM loans x WHERE x.reader_id=? AND x.book_id=b.book_id)
              GROUP BY b.book_id ORDER BY score DESC,b.book_id DESC LIMIT 4""",(rid(),rid())).fetchall()
            if personalized: rec=personalized; reason="根据你的历史借阅分类推荐未借过的图书"
    return page("catalog",books=books,cats=cats,q=q,category=cat,stats=stats,rec=rec,reason=reason,pg=pg,pages=max(1,(total+23)//24))

@app.get("/book/<int:i>")
def detail(i):
    with db() as c: b=c.execute("SELECT * FROM books WHERE book_id=?",(i,)).fetchone()
    if not b: abort(404)
    return page("detail",b=b)

@app.get("/cover/<int:i>")
def cover(i):
    with db() as c:
        b=c.execute("SELECT title,author,category FROM books WHERE book_id=?",(i,)).fetchone()
        img=c.execute("SELECT image FROM covers WHERE book_id=?",(i,)).fetchone()
    if not b: abort(404)
    if img: return Response(img[0],mimetype="image/jpeg")
    colors=["#194e50","#45546e","#8c5b43","#786640","#456453"]
    color=colors[i%len(colors)]
    title=b["title"][:36]; lines=[title[k:k+9] for k in range(0,len(title),9)]
    text="".join(f'<text x="24" y="{115+k*32}" font-size="25" fill="#fff8e8">{escape(t)}</text>' for k,t in enumerate(lines))
    svg=f'<svg xmlns="http://www.w3.org/2000/svg" width="280" height="390" viewBox="0 0 280 390"><rect width="280" height="390" rx="5" fill="{color}"/><rect x="12" y="12" width="256" height="366" fill="none" stroke="#dfc8a2"/><path d="M20 295 Q135 205 260 295 M20 310 Q135 220 260 310 M20 325 Q135 235 260 325" fill="none" stroke="#dfc8a2" opacity=".6"/><text x="24" y="48" fill="#dfc8a2" font-size="14">SMART LIBRARY</text>{text}<text x="24" y="265" fill="#fff8e8" font-size="15">{escape(b["author"][:15])}</text><text x="24" y="355" fill="#dfc8a2" font-size="12">馆藏 · 示意封面</text></svg>'
    return Response(svg,mimetype="image/svg+xml")

def borrow(c,b,r):
    if not c.execute("SELECT 1 FROM readers WHERE reader_id=?",(r,)).fetchone(): raise ValueError("读者不存在")
    if c.execute("SELECT COUNT(*) FROM loans WHERE reader_id=? AND return_date IS NULL",(r,)).fetchone()[0]>=5: raise ValueError("每位读者最多同时借5册")
    if c.execute("SELECT 1 FROM loans WHERE reader_id=? AND return_date IS NULL AND due_date<?",(r,today().isoformat())).fetchone(): raise ValueError("读者有超期图书，请先归还")
    if c.execute("UPDATE books SET stock=stock-1 WHERE book_id=? AND stock>0",(b,)).rowcount!=1: raise ValueError("库存不足")
    return c.execute("INSERT INTO loans(book_id,reader_id,borrow_date,due_date) VALUES(?,?,?,?)",(b,r,today().isoformat(),(today()+timedelta(days=30)).isoformat())).lastrowid

def return_book(c,i):
    l=c.execute("SELECT * FROM loans WHERE loan_id=? AND return_date IS NULL",(i,)).fetchone()
    if not l: raise ValueError("已归还或记录不存在")
    if c.execute("UPDATE books SET stock=stock+1 WHERE book_id=? AND stock<total",(l["book_id"],)).rowcount!=1: raise ValueError("库存异常，请管理员检查")
    c.execute("UPDATE loans SET return_date=? WHERE loan_id=?",(today().isoformat(),i))
    c.execute("UPDATE applications SET status='cancelled',decided=? WHERE loan_id=? AND status='pending'",(today().isoformat(),i))

@app.get("/my")
def my():
    require("reader")
    with db() as c:
        loans=c.execute("SELECT l.*,b.title FROM loans l JOIN books b USING(book_id) WHERE reader_id=? ORDER BY loan_id DESC",(rid(),)).fetchall()
        apps=c.execute("SELECT a.*,b.title FROM applications a JOIN books b USING(book_id) WHERE a.reader_id=? ORDER BY id DESC",(rid(),)).fetchall()
    return page("my",loans=loans,apps=apps)

@app.post("/apply")
def apply():
    require("reader")
    try:
        kind=field("kind")
        with db() as c:
            c.execute("BEGIN IMMEDIATE")
            if not c.execute("SELECT 1 FROM reader_accounts WHERE username=? AND reader_id=? AND active=1",(session.get("user"),rid())).fetchone(): raise ValueError("读者账号不可用")
            if kind=="cancel":
                if c.execute("UPDATE applications SET status='cancelled',decided=? WHERE id=? AND reader_id=? AND status='pending'",(today().isoformat(),number("id"),rid())).rowcount!=1: raise ValueError("申请不存在或已处理")
            else:
                loan=None
                if kind in ("renew","return"):
                    l=c.execute("SELECT * FROM loans WHERE loan_id=? AND reader_id=? AND return_date IS NULL",(number("id"),rid())).fetchone()
                    if not l: raise ValueError("没有可操作的个人借阅记录")
                    if kind=="renew" and (l["renew_count"]>=1 or not l["due_date"] or l["due_date"]<today().isoformat()): raise ValueError("仅未超期、已有应还日期且未续借的记录可续借")
                    loan=l["loan_id"]; b=l["book_id"]
                elif kind in ("borrow","reserve"):
                    b=number("id")
                    if not c.execute("SELECT 1 FROM books WHERE book_id=?",(b,)).fetchone(): raise ValueError("图书不存在")
                else: raise ValueError("未知申请")
                if c.execute("SELECT COUNT(*) FROM applications WHERE reader_id=? AND status='pending'",(rid(),)).fetchone()[0]>=10: raise ValueError("待处理申请最多10条")
                if c.execute("SELECT 1 FROM applications WHERE reader_id=? AND book_id=? AND status='pending' AND (kind=? OR (kind IN ('borrow','reserve') AND ? IN ('borrow','reserve')))",(rid(),b,kind,kind)).fetchone(): raise ValueError("已有待处理申请")
                c.execute("INSERT INTO applications(reader_id,book_id,kind,loan_id,created) VALUES(?,?,?,?,?)",(rid(),b,kind,loan,datetime.now(timezone.utc).isoformat(timespec="seconds")))
            audit(c,"读者申请",kind)
        flash("操作成功")
    except (ValueError,sqlite3.Error) as e: flash(str(e) if isinstance(e,ValueError) else "数据库操作失败")
    return redirect(url_for("my"))

@app.get("/dashboard")
def dashboard():
    require("admin")
    with db() as c:
        s=c.execute("SELECT COUNT(*),COALESCE(SUM(total),0),COALESCE(SUM(stock),0) FROM books").fetchone()
        count=c.execute("SELECT COUNT(*) FROM readers").fetchone()[0]
        overdue=c.execute("SELECT COUNT(*) FROM loans WHERE return_date IS NULL AND due_date<?",(today().isoformat(),)).fetchone()[0]
        pending=c.execute("SELECT COUNT(*) FROM applications WHERE status='pending'").fetchone()[0]
        trend=[]
        for d in range(6,-1,-1):
            day=(today()-timedelta(days=d)).isoformat()
            trend.append((day[5:],c.execute("SELECT COUNT(*) FROM loans WHERE borrow_date=?",(day,)).fetchone()[0]))
        cats=c.execute("SELECT category,SUM(total) n FROM books GROUP BY category ORDER BY n DESC LIMIT 12").fetchall()
        hot=c.execute("SELECT b.title,COUNT(l.loan_id) n FROM books b JOIN loans l USING(book_id) GROUP BY b.book_id ORDER BY n DESC,b.book_id LIMIT 10").fetchall()
    return page("dashboard",s=s,count=count,overdue=overdue,pending=pending,trend=trend,cats=cats,hot=hot)

@app.get("/manage")
def manage():
    require("admin")
    tab=request.args.get("tab","books")
    if tab not in ("books","readers","loans","requests","audit","excel"): tab="books"
    q=request.args.get("q","").strip()[:200]
    with db() as c:
        books=c.execute("SELECT * FROM books WHERE title LIKE ? OR author LIKE ? ORDER BY book_id DESC LIMIT 300",("%"+q+"%","%"+q+"%")).fetchall()
        readers=c.execute("SELECT r.*,a.username,a.active FROM readers r LEFT JOIN reader_accounts a USING(reader_id) ORDER BY reader_id DESC LIMIT 500").fetchall()
        loans=c.execute("SELECT l.*,b.title,r.name FROM loans l JOIN books b USING(book_id) JOIN readers r USING(reader_id) ORDER BY loan_id DESC LIMIT 500").fetchall()
        apps=c.execute("SELECT a.*,b.title,r.name FROM applications a JOIN books b USING(book_id) JOIN readers r USING(reader_id) ORDER BY a.status!='pending',a.id LIMIT 500").fetchall()
        logs=c.execute("SELECT * FROM audit ORDER BY id DESC LIMIT 200").fetchall()
    return page("manage",tab=tab,books=books,readers=readers,loans=loans,apps=apps,logs=logs,q=q)

def book_values():
    return (field("title"),field("author"),field("category",100,True) or "未分类",field("isbn",40,True),field("publisher",150,True),field("description",2000,True))

@app.post("/admin/action")
def admin_action():
    require("admin")
    tab=request.form.get("tab","books")
    try:
        a=field("action")
        with db() as c:
            c.execute("BEGIN IMMEDIATE")
            if a=="add_book":
                n=number("total")
                c.execute("INSERT INTO books(title,author,category,isbn,publisher,description,total,stock) VALUES(?,?,?,?,?,?,?,?)",book_values()+(n,n))
            elif a=="edit_book":
                i=number("id"); n=number("total")
                b=c.execute("SELECT total-stock FROM books WHERE book_id=?",(i,)).fetchone()
                if not b or n<b[0]: raise ValueError("总册数不能小于已借出数量")
                c.execute("UPDATE books SET title=?,author=?,category=?,isbn=?,publisher=?,description=?,total=?,stock=? WHERE book_id=?",book_values()+(n,n-b[0],i))
            elif a=="delete_book":
                i=number("id")
                if any(c.execute("SELECT 1 FROM "+t+" WHERE book_id=?",(i,)).fetchone() for t in ("loans","applications")): raise ValueError("存在历史记录，不能删除")
                c.execute("DELETE FROM books WHERE book_id=?",(i,))
            elif a=="cover":
                i=number("id")
                data=request.files["image"].read()
                with Image.open(io.BytesIO(data)) as im:
                    if im.width*im.height>12000000 or im.format not in ("JPEG","PNG","WEBP"): raise ValueError("仅支持普通 JPG、PNG、WebP 图片")
                    im.thumbnail((560,780))
                    out=io.BytesIO(); im.convert("RGB").save(out,"JPEG",quality=85)
                c.execute("INSERT INTO covers VALUES(?,?) ON CONFLICT(book_id) DO UPDATE SET image=excluded.image",(i,out.getvalue()))
            elif a=="add_reader":
                c.execute("INSERT INTO readers(name,phone) VALUES(?,?)",(field("name",60),field("phone",100)))
            elif a=="edit_reader":
                c.execute("UPDATE readers SET name=?,phone=? WHERE reader_id=?",(field("name",60),field("phone",100),number("id")))
            elif a=="delete_reader":
                i=number("id")
                if any(c.execute("SELECT 1 FROM "+t+" WHERE reader_id=?",(i,)).fetchone() for t in ("loans","applications","reader_accounts")): raise ValueError("存在账号或历史记录，不能删除")
                c.execute("DELETE FROM readers WHERE reader_id=?",(i,))
            elif a=="toggle_reader":
                c.execute("UPDATE reader_accounts SET active=1-active WHERE reader_id=?",(number("id"),))
                c.execute("DELETE FROM mobile_tokens WHERE username IN (SELECT username FROM reader_accounts WHERE reader_id=?)",(number("id"),))
            elif a=="borrow":
                b=number("book_id")
                if c.execute("SELECT 1 FROM applications WHERE book_id=? AND kind IN ('reserve','borrow') AND status='pending'",(b,)).fetchone(): raise ValueError("有待审批申请，请先处理队列")
                borrow(c,b,number("reader_id"))
            elif a=="return": return_book(c,number("id"))
            elif a in ("approve","reject"):
                i=number("id")
                x=c.execute("SELECT * FROM applications WHERE id=? AND status='pending'",(i,)).fetchone()
                if not x: raise ValueError("申请已处理")
                if a=="approve":
                    if x["kind"] in ("borrow","reserve"):
                        first=c.execute("SELECT MIN(id) FROM applications WHERE book_id=? AND kind IN ('borrow','reserve') AND status='pending'",(x["book_id"],)).fetchone()[0]
                        if first!=i: raise ValueError("请按申请顺序处理")
                        active=c.execute("SELECT active FROM reader_accounts WHERE reader_id=?",(x["reader_id"],)).fetchone()
                        if not active or not active[0]: raise ValueError("读者账号不可用")
                        borrow(c,x["book_id"],x["reader_id"])
                    elif x["kind"]=="return":
                        # Return helper cancels all pending requests, including this one; overwrite this decision below.
                        return_book(c,x["loan_id"])
                    elif x["kind"]=="renew":
                        l=c.execute("SELECT * FROM loans WHERE loan_id=? AND reader_id=? AND return_date IS NULL",(x["loan_id"],x["reader_id"])).fetchone()
                        if not l or l["renew_count"]>=1 or not l["due_date"] or l["due_date"]<today().isoformat(): raise ValueError("不满足续借条件")
                        if c.execute("SELECT 1 FROM applications WHERE book_id=? AND kind IN ('reserve','borrow') AND status='pending'",(l["book_id"],)).fetchone(): raise ValueError("存在等候申请，不可续借")
                        c.execute("UPDATE loans SET due_date=?,renew_count=renew_count+1 WHERE loan_id=?",((date.fromisoformat(l["due_date"])+timedelta(days=15)).isoformat(),l["loan_id"]))
                c.execute("UPDATE applications SET status=?,decided=? WHERE id=?",("approved" if a=="approve" else "rejected",today().isoformat(),i))
            else: raise ValueError("未知操作")
            audit(c,a,request.form.get("id",""))
        flash("操作成功")
    except (ValueError,sqlite3.Error,OSError,KeyError,Image.DecompressionBombError) as e:
        flash(str(e) if isinstance(e,ValueError) else "操作失败，请检查数据或图片")
    return redirect(url_for("manage",tab=tab))

HEAD=["书名","作者","分类","ISBN","出版社","简介","总册数"]
def excel_response(headers,rows,name):
    w=Workbook(); s=w.active; s.title="数据"; s.append(headers)
    for row in rows:
        s.append(list(row))
        # Force strings to literal text, including formula-like titles.
        for cell in s[s.max_row]:
            if isinstance(cell.value,str): cell.data_type="s"
    for cell in s[1]:
        cell.font=Font(bold=True,color="FFFFFF"); cell.fill=PatternFill("solid",fgColor="194E50")
    s.freeze_panes="A2"; s.auto_filter.ref=s.dimensions
    for col in s.columns: s.column_dimensions[col[0].column_letter].width=22
    out=io.BytesIO(); w.save(out); out.seek(0)
    return send_file(out,as_attachment=True,download_name=name,mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

@app.get("/excel/<kind>")
def excel(kind):
    require("admin")
    with db() as c:
        if kind=="template": return excel_response(HEAD,[("示例图书","示例作者","文学","", "", "",5)],"book_import_template.xlsx")
        if kind=="books": return excel_response(HEAD+["库存"],c.execute("SELECT title,author,category,isbn,publisher,description,total,stock FROM books"),"books.xlsx")
        if kind=="loans": return excel_response(["编号","图书","读者","借阅日","应还日","归还日"],c.execute("SELECT l.loan_id,b.title,r.name,l.borrow_date,l.due_date,l.return_date FROM loans l JOIN books b USING(book_id) JOIN readers r USING(reader_id)"),"loans.xlsx")
        if kind=="readers": return excel_response(["编号","姓名","联系方式"],c.execute("SELECT reader_id,name,phone FROM readers"),"readers.xlsx")
    abort(404)

@app.post("/excel/import")
def import_excel():
    require("admin")
    try:
        data=request.files["file"].read()
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            if sum(i.file_size for i in z.infolist())>12*1024*1024 or len(z.infolist())>100: raise ValueError("Excel 解压体积过大")
        w=load_workbook(io.BytesIO(data),read_only=True,data_only=False,keep_links=False)
        try:
            s=w.active
            if s.max_row and s.max_row>501 or s.max_column and s.max_column>8: raise ValueError("每次最多500行，使用导入模板")
            it=s.iter_rows(max_col=7,max_row=min(s.max_row or 501,501))
            if [c.value for c in next(it)]!=HEAD: raise ValueError("表头不符合模板")
            rows=[]
            for cells in it:
                if all(c.value is None for c in cells): continue
                if any(c.data_type=="f" for c in cells): raise ValueError("不接受公式")
                vals=[str(c.value).strip() if c.value is not None else "" for c in cells[:6]]
                if not vals[0] or not vals[1] or any(len(v)>lim for v,lim in zip(vals,[200,200,100,40,150,2000])): raise ValueError("书名、作者或字段长度不合法")
                n=cells[6].value
                if isinstance(n,bool) or not isinstance(n,(int,float)) or int(n)!=n or not 0<=n<=1000000: raise ValueError("总册数必须为非负整数")
                vals[2]=vals[2] or "未分类"; rows.append(tuple(vals)+(int(n),int(n)))
        finally: w.close()
        with db() as c:
            c.execute("BEGIN IMMEDIATE")
            c.executemany("INSERT INTO books(title,author,category,isbn,publisher,description,total,stock) VALUES(?,?,?,?,?,?,?,?)",rows)
            audit(c,"Excel导入",len(rows))
        flash(f"成功导入 {len(rows)} 条图书记录")
    except Exception as e:
        app.logger.warning("Import failed: %s",type(e).__name__)
        flash(str(e) if isinstance(e,ValueError) else "导入失败，原有数据未改变")
    return redirect(url_for("manage",tab="excel"))

@app.cli.command("backup-db")
def backup_db():
    dest=ROOT.parent/("library_db_backup_"+datetime.now().strftime("%Y%m%d_%H%M%S_%f")+".db")
    with sqlite3.connect(DB) as src, sqlite3.connect(dest) as dst: src.backup(dst)
    os.chmod(dest,0o600); print(dest)

@app.cli.command("check-db")
def check_db():
    with db() as c:
        print("integrity:",c.execute("PRAGMA integrity_check").fetchone()[0])
        print("foreign key issues:",len(c.execute("PRAGMA foreign_key_check").fetchall()))
        for t in ("books","readers","loans","admins","reader_accounts","applications"):
            print(t,c.execute("SELECT COUNT(*) FROM "+t).fetchone()[0])
        print("stock inconsistencies:",c.execute("SELECT COUNT(*) FROM books b WHERE total-stock != (SELECT COUNT(*) FROM loans l WHERE l.book_id=b.book_id AND l.return_date IS NULL)").fetchone()[0])

@app.cli.command("set-admin")
def set_admin():
    import getpass
    password=getpass.getpass("New admin password (at least 12 characters): ")
    if len(password)<12 or password!=getpass.getpass("Confirm password: "):
        raise SystemExit("Password too short or confirmation does not match")
    with db() as c:
        c.execute("INSERT INTO admins(username,password_hash) VALUES(?,?) ON CONFLICT(username) DO UPDATE SET password_hash=excluded.password_hash,auth_epoch=admins.auth_epoch+1",
                  ("admin",generate_password_hash(password)))
    print("Admin account configured.")


from api_v4 import install_v4
install_v4(app, db, today, attempt, audit, apply, page)

if __name__=="__main__":
    app.config["SESSION_COOKIE_SECURE"]=False
    app.run()
