#!/usr/bin/env python3
"""维护助手：中台“维护”页背后真正碰服务器的那一层（docs/10-maint.md）。

中台以普通用户 opc 运行，看不到 /opt、/root 和 docker 里的数据库。这个脚本由 root 拥有，
sudoers 只放行它一个：opc 能做的事 = 这个脚本允许的事，别的一概做不了。

  echo '{"op":"ls","path":"/opt"}' | sudo -n /usr/local/sbin/opc-maint

规矩（写死在这里，不靠中台自觉）：
- 只能碰配置里的根目录；路径先解析符号链接再判断，跳不出去。
- 受保护的文件（口令、私钥、.env、sudoers……）只显示名字：不能看、不能下载、不能删。
- 没有“删除”：删 = 移进回收站，带原路径和权限，能原样恢复。只有在回收站里“彻底删除”才真删。
- 正被运行中的服务或容器用着的目录，不让移走（会把线上项目弄挂）。
- 数据库只读：看大小、表、行数；能做备份，不能改数据、不能从网页恢复。
- 每个操作（成功、失败、被拒）都写审计日志。
输入：stdin 一个 JSON {op, ...}；输出：stdout 一个 JSON（cat 例外：直接输出文件内容）。"""
import fnmatch
import json
import os
import pwd
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import time
import uuid

CONFIG = "/etc/opc-maint/maint.json"
DEFAULTS = {
    "roots": [                                    # mode：rw = 能移进回收站；ro = 只能看
        {"path": "/opt", "mode": "rw", "label": "项目程序"},
        {"path": "/srv", "mode": "rw", "label": "站点数据"},
        {"path": "/var/www", "mode": "rw", "label": "网页"},
        {"path": "/root", "mode": "rw", "label": "root 家目录"},
        {"path": "/home", "mode": "rw", "label": "用户家目录"},
        {"path": "/var/log", "mode": "rw", "label": "日志"},
        {"path": "/var/backups/opc", "mode": "rw", "label": "中台备份"},
        {"path": "/tmp", "mode": "rw", "label": "临时文件"},
        {"path": "/etc", "mode": "ro", "label": "系统配置"},
        {"path": "/var/lib", "mode": "ro", "label": "服务数据"},
    ],
    "protected": [                                # 只显示名字：不能看、不能下载、不能删
        "/etc/shadow*", "/etc/gshadow*", "/etc/sudoers", "/etc/sudoers.d", "/etc/sudoers.d/*", "/etc/ssh/*key*",
        "/etc/opcsuperagent/env", "/etc/youai-tunnel", "/etc/youai-tunnel/*", "/etc/opc-maint", "/etc/opc-maint/*",
        "/etc/letsencrypt/archive", "/etc/letsencrypt/archive/*", "/etc/letsencrypt/live/*/privkey*",
        "*/.ssh", "*/.ssh/*", "*/.gnupg", "*/.gnupg/*", "*/.docker/config.json", "*/.bash_history", "*/.psql_history",
        "*.env", "*/.env", "*/.env.*", "*/env", "*secret*", "*secrets*", "*.pem", "*.key", "*/id_rsa*", "*/id_ed25519*",
        "*/id_ecdsa*", "*/.netrc", "*/.pgpass", "*/credentials*", "*/.git-credentials",
        "/var/lib/docker", "/var/lib/docker/*", "/var/lib/containerd", "/var/lib/containerd/*",
    ],
    "trash_dir": "/var/backups/opc/.trash",
    "backup_dir": "/var/backups/opc",
    "audit_log": "/var/log/opc-maint.log",
    "sqlite": ["/var/lib/opcsuperagent/opcsuperagent.db"],   # 另外会在 rw 根目录里找 *.db / *.sqlite
    "read_max": 262144,                            # 预览最多 256 KB
    "download_max": 536870912,                     # 下载最多 512 MB
}
SECRET_LINE = re.compile(r"(?i)((?:pass(?:word|wd)?|token|secret|api[_-]?key|access[_-]?key|private[_-]?key|dsn|auth)[\w.-]*\s*[=:]\s*[\"']?)([^\s\"']{3,})")
URL_CRED = re.compile(r"(\w+://[^:/\s@]+:)([^@\s]+)(@)")


class Refused(Exception):
    pass


def load_config():
    path = CONFIG
    if os.environ.get("OPC_MAINT_CONFIG") and "SUDO_USER" not in os.environ:   # 经 sudo 调用时只认固定配置（测试、本机开发才用环境变量）
        path = os.environ["OPC_MAINT_CONFIG"]
    cfg = dict(DEFAULTS)
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            cfg.update(json.load(f))
    cfg["roots"] = [dict(r, path=os.path.realpath(r["path"])) for r in cfg["roots"]]
    return cfg


C = None


def audit(op, args, ok, detail=""):
    rec = {"at": round(time.time(), 1), "op": op, "by": args.get("by") or "", "sudo_user": os.environ.get("SUDO_USER", ""),
           "path": args.get("path") or args.get("db") or args.get("id") or "", "ok": ok, "detail": str(detail)[:300]}
    try:
        os.makedirs(os.path.dirname(C["audit_log"]), exist_ok=True)
        with open(C["audit_log"], "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        os.chmod(C["audit_log"], 0o640)
    except OSError:
        pass


# ---------- 路径规矩
def root_of(p):
    best = None
    for r in C["roots"]:
        if p == r["path"] or p.startswith(r["path"].rstrip("/") + "/"):
            if not best or len(r["path"]) > len(best["path"]):
                best = r
    return best


def is_protected(p):
    pats = C["protected"]
    parts = p.split("/")
    for i in range(2, len(parts) + 1):            # 本身或任何一级上级命中都算
        sub = "/".join(parts[:i]) or "/"
        if any(fnmatch.fnmatch(sub, pat) for pat in pats):
            return True
    return False


def resolve(path, need=None):
    if not isinstance(path, str) or not path.startswith("/") or "\x00" in path:
        raise Refused("路径要写绝对路径")
    real = os.path.realpath(path)
    r = root_of(real)
    if not r:
        raise Refused(f"不在可管理的目录里：{real}")
    if need in ("read", "write") and is_protected(real):
        raise Refused("受保护的文件（口令、私钥、配置凭据之类）：只显示名字，不能看、不能下载、不能删")
    if need == "write" and r["mode"] != "rw":
        raise Refused(f"{r['path']}（{r.get('label', '')}）是只读目录，不能移进回收站")
    return real, r


def in_use_paths():
    """运行中的 systemd 服务的工作目录、程序路径，docker 容器挂载的宿主机目录。"""
    used = set()
    try:
        out = subprocess.run(["systemctl", "list-units", "--type=service", "--state=running", "--no-legend", "--plain"],
                             capture_output=True, text=True, timeout=10).stdout
        units = [l.split()[0] for l in out.splitlines() if l.strip()]
        if units:
            out = subprocess.run(["systemctl", "show", "-p", "WorkingDirectory", "-p", "ExecStart", *units],
                                 capture_output=True, text=True, timeout=15).stdout
            for line in out.splitlines():
                if line.startswith("WorkingDirectory=") and line[17:].startswith("/"):
                    used.add(os.path.realpath(line[17:].lstrip("-")))
                for m in re.finditer(r"path=(/[^ ;]+)", line):
                    used.add(os.path.realpath(m.group(1)))
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        ids = subprocess.run(["docker", "ps", "-q"], capture_output=True, text=True, timeout=10).stdout.split()
        if ids:
            out = subprocess.run(["docker", "inspect", "-f", "{{range .Mounts}}{{.Source}}\n{{end}}", *ids],
                                 capture_output=True, text=True, timeout=15).stdout
            used |= {os.path.realpath(l.strip()) for l in out.splitlines() if l.strip().startswith("/")}
    except (OSError, subprocess.SubprocessError):
        pass
    return used


def check_movable(real, r):
    if real == r["path"] or any(real == x["path"] for x in C["roots"]):
        raise Refused("不能把整个管理目录移走")
    if os.path.ismount(real):
        raise Refused("这是一个挂载点，不能移走")
    trash = os.path.realpath(C["trash_dir"])
    if real == trash or real.startswith(trash + "/") or trash.startswith(real + "/"):
        raise Refused("回收站本身不能移进回收站")
    if os.path.isdir(real) and not os.path.islink(real):
        for dp, dns, fns in os.walk(real):
            if any(is_protected(os.path.join(dp, n)) for n in dns + fns):
                raise Refused("这个目录里有受保护的文件（口令、私钥之类），不能整体移走；请在服务器上手动处理")
            if dp.count("/") - real.count("/") > 6:
                dns[:] = []
    for u in in_use_paths():                      # 本身或下面有东西正被用着；在用的目录里面单个文件（比如旧日志）可以移
        if u == real or u.startswith(real.rstrip("/") + "/"):
            raise Refused(f"正被运行中的服务或容器使用（{u}）：先停掉那个服务再来")


def entry(path, name=None):
    full = os.path.join(path, name) if name else path
    try:
        st = os.lstat(full)
    except OSError:
        return None
    kind = "dir" if stat.S_ISDIR(st.st_mode) else "link" if stat.S_ISLNK(st.st_mode) else "file" if stat.S_ISREG(st.st_mode) else "other"
    try:
        owner = pwd.getpwuid(st.st_uid).pw_name
    except KeyError:
        owner = str(st.st_uid)
    e = {"name": name or os.path.basename(full), "type": kind, "size": st.st_size if kind == "file" else None,
         "mtime": int(st.st_mtime), "owner": owner, "mode": stat.filemode(st.st_mode)}
    real = os.path.realpath(full)
    if is_protected(real) or is_protected(full):
        e["protected"] = True
    if kind == "link":
        e["target"] = os.readlink(full)
    return e


# ---------- 文件
def op_roots(a):
    out = []
    for r in C["roots"]:
        if os.path.isdir(r["path"]):
            out.append({"path": r["path"], "mode": r["mode"], "label": r.get("label", "")})
    return {"roots": out, "trash_dir": C["trash_dir"], "backup_dir": C["backup_dir"]}


def op_ls(a):
    real, r = resolve(a.get("path"))
    if is_protected(real):
        raise Refused("受保护的目录：不能打开")
    if not os.path.isdir(real):
        raise Refused("不是目录")
    names = sorted(os.listdir(real))
    items = [e for e in (entry(real, n) for n in names[:3000]) if e]
    items.sort(key=lambda e: (e["type"] != "dir", e["name"].lower()))
    return {"path": real, "root": r["path"], "mode": r["mode"], "entries": items, "truncated": len(names) > 3000,
            "parent": os.path.dirname(real) if real != r["path"] else None}


def is_text(b):
    if b"\x00" in b[:8192]:
        return False
    try:
        b[:8192].decode("utf-8")
        return True
    except UnicodeDecodeError as ex:
        return ex.start > 8000                        # 只是截断在多字节字符中间


def mask(text):
    text = URL_CRED.sub(lambda m: m.group(1) + "***" + m.group(3), text)
    return SECRET_LINE.sub(lambda m: m.group(1) + "***", text)


def op_read(a):
    real, r = resolve(a.get("path"), "read")
    if not os.path.isfile(real):
        raise Refused("不是普通文件")
    size = os.path.getsize(real)
    n = C["read_max"]
    tail = bool(a.get("tail"))
    with open(real, "rb") as f:
        if tail and size > n:
            f.seek(size - n)
        b = f.read(n)
    if not is_text(b):
        return {"path": real, "size": size, "binary": True}
    text = b.decode("utf-8", "replace")
    masked = mask(text)
    return {"path": real, "size": size, "text": masked, "truncated": size > n, "tail": tail and size > n,
            "masked": masked != text}


def op_cat(a):
    real, r = resolve(a.get("path"), "read")
    if not os.path.isfile(real):
        raise Refused("不是普通文件")
    if os.path.getsize(real) > C["download_max"]:
        raise Refused(f"文件超过 {C['download_max'] // 1048576} MB，请在服务器上用 scp 拿")
    audit("cat", a, True)
    with open(real, "rb") as f:
        shutil.copyfileobj(f, sys.stdout.buffer, 1 << 20)
    return None


def du(path, timeout=60):
    try:
        out = subprocess.run(["du", "-xb", "--max-depth=1", path], capture_output=True, text=True, timeout=timeout).stdout
    except subprocess.TimeoutExpired:
        return None
    sizes = {}
    for line in out.splitlines():
        s, _, p = line.partition("\t")
        if s.isdigit():
            sizes[p] = int(s)
    return sizes


def op_size(a):
    real, r = resolve(a.get("path"))
    if not os.path.isdir(real):
        return {"path": real, "total": os.path.getsize(real), "children": []}
    sizes = du(real, 90)
    if sizes is None:
        raise Refused("目录太大，90 秒内没算完")
    total = sizes.pop(real, None)
    kids = sorted(({"name": os.path.basename(p), "size": s} for p, s in sizes.items()), key=lambda x: -x["size"])
    return {"path": real, "total": total, "children": kids[:200]}


def op_disk(a):
    st = os.statvfs("/")
    disk = {"total": st.f_blocks * st.f_frsize, "free": st.f_bavail * st.f_frsize}
    disk["used"] = disk["total"] - st.f_bfree * st.f_frsize
    roots = []
    for r in C["roots"]:
        if os.path.isdir(r["path"]) and r["path"] != "/var/lib":
            s = du(r["path"], 60) or {}
            roots.append({"path": r["path"], "label": r.get("label", ""), "size": s.get(r["path"])})
    out = {"disk": disk, "roots": sorted(roots, key=lambda x: -(x["size"] or 0))}
    try:
        lines = subprocess.run(["docker", "system", "df", "--format", "{{json .}}"], capture_output=True, text=True, timeout=30).stdout
        out["docker"] = [json.loads(l) for l in lines.splitlines() if l.strip()]
    except (OSError, subprocess.SubprocessError, ValueError):
        out["docker"] = None
    try:
        j = subprocess.run(["journalctl", "--disk-usage"], capture_output=True, text=True, timeout=10).stdout.strip()
        out["journal"] = j
    except (OSError, subprocess.SubprocessError):
        out["journal"] = None
    tr = C["trash_dir"]
    out["trash"] = (du(tr, 30) or {}).get(os.path.realpath(tr)) if os.path.isdir(tr) else 0
    return out


def op_big(a):
    """大文件：在 rw 根目录里找超过 min_mb 的文件，最多 100 个。"""
    mb = max(10, int(a.get("min_mb") or 100))
    found = []
    for r in C["roots"]:
        if r["mode"] != "rw" or not os.path.isdir(r["path"]):
            continue
        try:
            out = subprocess.run(["find", r["path"], "-xdev", "-type", "f", "-size", f"+{mb}M", "-printf", "%s\t%T@\t%p\n"],
                                 capture_output=True, text=True, timeout=60).stdout
        except subprocess.TimeoutExpired:
            continue
        for line in out.splitlines():
            s, t, p = line.split("\t", 2)
            if not is_protected(p) and not p.startswith(os.path.realpath(C["trash_dir"]) + "/"):
                found.append({"path": p, "size": int(s), "mtime": int(float(t))})
    found.sort(key=lambda x: -x["size"])
    return {"min_mb": mb, "files": found[:100]}


# ---------- 回收站
def trash_items():
    tr = C["trash_dir"]
    items = []
    if not os.path.isdir(tr):
        return items
    for d in sorted(os.listdir(tr), reverse=True):
        meta = os.path.join(tr, d, "meta.json")
        if os.path.exists(meta):
            with open(meta, encoding="utf-8") as f:
                m = json.load(f)
            m["id"] = d
            items.append(m)
    return items


def op_trash(a):
    real, r = resolve(a.get("path"), "write")
    if not os.path.lexists(real):
        raise Refused("不存在")
    if a.get("confirm") != os.path.basename(real):
        raise Refused("确认名不对：要输入要移走的文件或目录名")
    check_movable(real, r)
    st = os.lstat(real)
    size = st.st_size if not stat.S_ISDIR(st.st_mode) else (du(real, 60) or {}).get(real)
    tid = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
    box = os.path.join(C["trash_dir"], tid)
    os.makedirs(box, mode=0o700)
    os.chmod(C["trash_dir"], 0o700)
    meta = {"path": real, "name": os.path.basename(real), "type": "dir" if stat.S_ISDIR(st.st_mode) else "file",
            "size": size, "uid": st.st_uid, "gid": st.st_gid, "mode": st.st_mode, "at": int(time.time()), "by": a.get("by", "")}
    shutil.move(real, os.path.join(box, "item"))
    with open(os.path.join(box, "meta.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False)
    audit("trash", a, True, tid)
    return {"ok": True, "id": tid, "item": meta}


def find_trash(tid):
    if not isinstance(tid, str) or not re.fullmatch(r"[0-9]{8}-[0-9]{6}-[0-9a-f]{6}", tid):
        raise Refused("回收站编号不对")
    box = os.path.join(C["trash_dir"], tid)
    if not os.path.exists(os.path.join(box, "meta.json")):
        raise Refused("回收站里没有这一项")
    with open(os.path.join(box, "meta.json"), encoding="utf-8") as f:
        return box, json.load(f)


def op_trash_list(a):
    items = trash_items()
    return {"items": items, "total": sum(i.get("size") or 0 for i in items)}


def op_restore(a):
    box, m = find_trash(a.get("id"))
    dest = m["path"]
    if os.path.lexists(dest):
        raise Refused(f"原位置已经有同名的东西了：{dest}")
    parent = os.path.dirname(dest)
    if not os.path.isdir(parent):
        raise Refused(f"原来的上级目录不在了：{parent}")
    shutil.move(os.path.join(box, "item"), dest)
    try:
        os.lchown(dest, m["uid"], m["gid"])
        if not stat.S_ISLNK(m["mode"]):
            os.chmod(dest, stat.S_IMODE(m["mode"]))
    except OSError:
        pass
    shutil.rmtree(box)
    audit("restore", a, True, dest)
    return {"ok": True, "path": dest}


def op_purge(a):
    box, m = find_trash(a.get("id"))
    if a.get("confirm") != m["name"]:
        raise Refused("确认名不对：彻底删除要输入原来的名字")
    shutil.rmtree(box)
    audit("purge", a, True, m["path"])
    return {"ok": True}


# ---------- 数据库（只读 + 备份）
def docker_containers():
    try:
        out = subprocess.run(["docker", "ps", "--format", "{{.Names}}\t{{.Image}}"], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    return [tuple(l.split("\t", 1)) for l in out.splitlines() if "\t" in l]


def container_env(name):
    out = subprocess.run(["docker", "inspect", "-f", "{{range .Config.Env}}{{println .}}{{end}}", name],
                         capture_output=True, text=True, timeout=10).stdout
    return dict(l.split("=", 1) for l in out.splitlines() if "=" in l)


def pg_user(name):
    env = container_env(name)
    return env.get("POSTGRES_USER") or "postgres"


def psql(name, db, sql, user=None, timeout=30):
    user = user or pg_user(name)
    cmd = ["docker", "exec", name, "psql", "-U", user, "-d", db, "-AtX", "-F", "\t", "-v", "ON_ERROR_STOP=1",
           "-c", "SET default_transaction_read_only = on; " + sql]
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if p.returncode != 0 and user != "postgres":
        return psql(name, db, sql, "postgres", timeout)
    if p.returncode != 0:
        raise Refused("psql 出错：" + (p.stderr.strip()[:300] or "未知"))
    return [l.split("\t") for l in p.stdout.splitlines() if l and not l.startswith("SET")]


def sqlite_files():
    found = []
    for p in C.get("sqlite") or []:
        if os.path.isfile(p):
            found.append(os.path.realpath(p))
    for r in C["roots"]:
        if r["mode"] != "rw" or r["path"] in ("/tmp", "/var/log") or not os.path.isdir(r["path"]):
            continue
        try:
            out = subprocess.run(["find", r["path"], "-xdev", "-maxdepth", "5", "-type", "f", "(", "-name", "*.db", "-o", "-name",
                                  "*.sqlite", "-o", "-name", "*.sqlite3", ")", "-size", "+0"],
                                 capture_output=True, text=True, timeout=30).stdout
        except subprocess.TimeoutExpired:
            continue
        for p in out.splitlines():
            if "/node_modules/" in p or is_protected(p) or p.startswith(os.path.realpath(C["backup_dir"]) + "/"):
                continue
            try:
                with open(p, "rb") as f:
                    if f.read(16) == b"SQLite format 3\x00":
                        found.append(os.path.realpath(p))
            except OSError:
                pass
    return sorted(set(found))


def op_db_list(a):
    dbs, errors = [], []
    for name, image in docker_containers():
        low = image.lower()
        if "postgres" in low or "timescale" in low:
            try:
                rows = psql(name, "postgres", "SELECT datname, pg_database_size(datname) FROM pg_database WHERE NOT datistemplate ORDER BY 2 DESC")
                for dn, size in rows:
                    dbs.append({"id": f"pg:{name}/{dn}", "kind": "postgres", "container": name, "image": image, "name": dn, "size": int(size)})
            except (Refused, subprocess.SubprocessError, OSError) as ex:
                errors.append(f"{name}：{ex}")
        elif low.startswith("redis") or "/redis" in low:
            try:
                info = subprocess.run(["docker", "exec", name, "redis-cli", "INFO"], capture_output=True, text=True, timeout=15).stdout
                kv = dict(l.split(":", 1) for l in info.splitlines() if ":" in l and not l.startswith("#"))
                keys = sum(int(re.search(r"keys=(\d+)", v).group(1)) for k, v in kv.items() if re.fullmatch(r"db\d+", k))
                dbs.append({"id": f"redis:{name}", "kind": "redis", "container": name, "image": image, "name": name,
                            "size": int(kv.get("used_memory", "0").strip() or 0), "keys": keys})
            except (subprocess.SubprocessError, OSError, AttributeError, ValueError) as ex:
                errors.append(f"{name}：{ex}")
    for p in sqlite_files():
        dbs.append({"id": f"sqlite:{p}", "kind": "sqlite", "name": os.path.basename(p), "path": p, "size": os.path.getsize(p)})
    return {"dbs": dbs, "errors": errors}


def parse_db(dbid):
    if not isinstance(dbid, str):
        raise Refused("数据库编号不对")
    if dbid.startswith("pg:"):
        name, _, db = dbid[3:].partition("/")
        if not any(n == name and ("postgres" in i.lower() or "timescale" in i.lower()) for n, i in docker_containers()):
            raise Refused("没有这个 Postgres 容器")
        if not re.fullmatch(r"[\w.-]+", db or ""):
            raise Refused("数据库名不对")
        return "postgres", name, db
    if dbid.startswith("redis:"):
        name = dbid[6:]
        if not any(n == name for n, i in docker_containers()):
            raise Refused("没有这个 redis 容器")
        return "redis", name, None
    if dbid.startswith("sqlite:"):
        p = os.path.realpath(dbid[7:])
        resolve(p, "read")
        if p not in sqlite_files():
            raise Refused("不是已发现的 SQLite 数据库")
        return "sqlite", p, None
    raise Refused("数据库编号不对")


def op_db_tables(a):
    kind, x, db = parse_db(a.get("db"))
    if kind == "postgres":
        rows = psql(x, db, "SELECT schemaname||'.'||relname, n_live_tup, pg_total_relation_size(relid) FROM pg_stat_user_tables "
                           "ORDER BY 3 DESC LIMIT 300")
        return {"tables": [{"name": n, "rows": int(r), "size": int(s), "estimate": True} for n, r, s in rows]}
    if kind == "sqlite":
        con = sqlite3.connect(f"file:{x}?mode=ro", uri=True, timeout=5)
        try:
            names = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
            out = []
            for n in names[:300]:
                try:
                    out.append({"name": n, "rows": con.execute(f'SELECT count(*) FROM "{n.replace(chr(34), chr(34) * 2)}"').fetchone()[0]})
                except sqlite3.Error as ex:
                    out.append({"name": n, "rows": None, "error": str(ex)})
            return {"tables": out}
        finally:
            con.close()
    info = subprocess.run(["docker", "exec", x, "redis-cli", "INFO", "keyspace"], capture_output=True, text=True, timeout=15).stdout
    return {"tables": [{"name": l.split(":")[0], "rows": int(re.search(r"keys=(\d+)", l).group(1))}
                       for l in info.splitlines() if re.match(r"db\d+:", l)]}


def backup_name(kind, x, db):
    safe = lambda s: re.sub(r"[^\w.-]+", "_", s)
    ts = time.strftime("%Y%m%d-%H%M%S")
    if kind == "postgres":
        return f"pg-{safe(x)}-{safe(db)}-{ts}.dump"
    if kind == "redis":
        return f"redis-{safe(x)}-{ts}.rdb"
    return f"sqlite-{safe(os.path.basename(x))}-{ts}.db"


def op_backup(a):
    kind, x, db = parse_db(a.get("db"))
    bd = C["backup_dir"]
    os.makedirs(bd, exist_ok=True)
    os.chmod(bd, 0o700)
    dest = os.path.join(bd, backup_name(kind, x, db))
    tmp = dest + ".part"
    t0 = time.time()
    try:
        if kind == "postgres":
            with open(tmp, "wb") as f:
                p = subprocess.run(["docker", "exec", x, "pg_dump", "-U", pg_user(x), "-Fc", db], stdout=f, stderr=subprocess.PIPE, timeout=3600)
            if p.returncode != 0:
                raise Refused("pg_dump 出错：" + p.stderr.decode("utf-8", "replace")[:300])
        elif kind == "redis":
            inside = f"/tmp/opc-backup-{uuid.uuid4().hex[:8]}.rdb"
            p = subprocess.run(["docker", "exec", x, "redis-cli", "--rdb", inside], capture_output=True, text=True, timeout=600)
            if p.returncode != 0:
                raise Refused("redis 备份出错：" + (p.stderr or p.stdout)[:300])
            subprocess.run(["docker", "cp", f"{x}:{inside}", tmp], check=True, capture_output=True, timeout=600)
            subprocess.run(["docker", "exec", x, "rm", "-f", inside], capture_output=True, timeout=30)
        else:
            src = sqlite3.connect(f"file:{x}?mode=ro", uri=True, timeout=30)
            dst = sqlite3.connect(tmp)
            try:
                src.backup(dst)
            finally:
                dst.close()
                src.close()
        os.chmod(tmp, 0o600)
        os.replace(tmp, dest)
    except Exception:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise
    res = {"ok": True, "file": dest, "size": os.path.getsize(dest), "sec": round(time.time() - t0, 1)}
    audit("backup", a, True, dest)
    return res


def op_backups(a):
    bd = C["backup_dir"]
    files = []
    if os.path.isdir(bd):
        for n in sorted(os.listdir(bd), reverse=True):
            p = os.path.join(bd, n)
            if os.path.isfile(p) and not n.endswith(".part"):
                files.append({"path": p, "name": n, "size": os.path.getsize(p), "mtime": int(os.path.getmtime(p))})
    return {"dir": bd, "files": files, "total": sum(f["size"] for f in files)}


def op_audit(a):
    n = min(500, int(a.get("n") or 100))
    try:
        with open(C["audit_log"], encoding="utf-8") as f:
            lines = f.readlines()[-n:]
    except OSError:
        return {"items": []}
    out = []
    for l in reversed(lines):
        try:
            out.append(json.loads(l))
        except ValueError:
            pass
    return {"items": out}


OPS = {"roots": op_roots, "ls": op_ls, "read": op_read, "cat": op_cat, "size": op_size, "disk": op_disk, "big": op_big,
       "trash": op_trash, "trash_list": op_trash_list, "restore": op_restore, "purge": op_purge,
       "db_list": op_db_list, "db_tables": op_db_tables, "backup": op_backup, "backups": op_backups, "audit": op_audit, "ping": lambda a: {"ok": True, "root": os.geteuid() == 0}}
LOGGED = {"trash", "restore", "purge", "backup"}            # 成功的在各自函数里记；失败、被拒的统一在这里记


def main():
    global C
    C = load_config()
    try:
        a = json.loads(sys.stdin.read(65536) or "{}")
        if not isinstance(a, dict):
            raise ValueError
    except ValueError:
        print(json.dumps({"error": "输入不是 JSON 对象"}, ensure_ascii=False))
        return 2
    op = a.get("op")
    if op not in OPS:
        print(json.dumps({"error": f"没有这个操作：{op}"}, ensure_ascii=False))
        return 2
    try:
        res = OPS[op](a)
    except Refused as ex:
        if op in LOGGED or op == "cat":
            audit(op, a, False, ex)
        print(json.dumps({"error": str(ex)}, ensure_ascii=False))
        return 1
    except Exception as ex:                                 # noqa: BLE001 — 任何意外都回成一句话，不留半截 JSON
        if op in LOGGED or op == "cat":
            audit(op, a, False, repr(ex))
        print(json.dumps({"error": f"{type(ex).__name__}: {ex}"}, ensure_ascii=False))
        return 1
    if res is not None:
        sys.stdout.write(json.dumps(res, ensure_ascii=False, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
