"""维护系统：维护助手的规矩（目录白名单、跳不出去、受保护文件、只读目录、回收站能恢复、确认名、打码、SQLite 只读 + 备份），
以及中台接口（要口令、慢操作走后台任务、下载）。测试里不经 sudo：OPC_MAINT_CMD 直接调脚本，OPC_MAINT_CONFIG 指到临时目录。"""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
HELPER = os.path.join(HERE, "..", "scripts", "opc_maint.py")


@unittest.skipUnless(sys.platform.startswith("linux"), "维护助手只在 Linux 服务器上用（用 GNU du）")
class Helper(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        j = lambda *p: os.path.join(self.d, *p)
        for p in ("opt/app/logs", "opt/app/conf", "etc", "backups", "outside"):
            os.makedirs(j(p))
        with open(j("opt/app/logs/old.log"), "w") as f:
            f.write("line\n" * 100)
        with open(j("opt/app/conf/settings.ini"), "w") as f:
            f.write("db_password = hunter22\nurl = postgres://u:pa55w0rd@h/db\nname = ok\n")
        with open(j("opt/app/.env"), "w") as f:
            f.write("TOKEN=abc\n")
        with open(j("etc/hosts"), "w") as f:
            f.write("127.0.0.1 x\n")
        with open(j("outside/secret.txt"), "w") as f:
            f.write("nope")
        os.symlink(j("outside"), j("opt/link-out"))
        con = sqlite3.connect(j("opt/app/data.db"))
        con.execute("create table t(x)")
        con.executemany("insert into t values (?)", [(i,) for i in range(42)])
        con.commit()
        con.close()
        self.cfg = j("maint.json")
        with open(self.cfg, "w") as f:
            json.dump({"roots": [{"path": j("opt"), "mode": "rw", "label": "程序"}, {"path": j("etc"), "mode": "ro", "label": "配置"},
                                 {"path": j("backups"), "mode": "rw", "label": "备份"}],
                       "trash_dir": j("backups/.trash"), "backup_dir": j("backups"), "audit_log": j("audit.log"), "sqlite": []}, f)
        self.j = j

    def tearDown(self):
        shutil.rmtree(self.d)

    def call(self, **req):
        env = dict(os.environ, OPC_MAINT_CONFIG=self.cfg)
        p = subprocess.run([sys.executable, HELPER], input=json.dumps(req).encode(), capture_output=True, env=env, timeout=60)
        return json.loads(p.stdout or b"{}") if req.get("op") != "cat" or p.returncode else p.stdout

    def test_paths(self):
        r = self.call(op="ls", path=self.j("opt/app"))
        names = {e["name"]: e for e in r["entries"]}
        self.assertTrue(names[".env"].get("protected"))                     # 受保护：看得到名字
        self.assertNotIn("protected", names["logs"])
        for bad in (self.j("outside"), self.j("opt/../outside"), self.j("opt/link-out"), "relative/path", "/"):
            self.assertIn("error", self.call(op="ls", path=bad), bad)          # 跳不出白名单（符号链接也不行）
        self.assertIn("受保护", self.call(op="read", path=self.j("opt/app/.env"))["error"])
        self.assertIn("error", self.call(op="cat", path=self.j("opt/app/.env")))
        self.assertIn("error", self.call(op="read", path=self.j("opt/link-out/secret.txt")))

    def test_read_masks_secrets(self):
        r = self.call(op="read", path=self.j("opt/app/conf/settings.ini"))
        self.assertTrue(r["masked"])
        self.assertNotIn("hunter22", r["text"])
        self.assertNotIn("pa55w0rd", r["text"])
        self.assertIn("name = ok", r["text"])
        self.assertEqual(self.call(op="cat", path=self.j("opt/app/logs/old.log")), b"line\n" * 100)   # 下载是原文件

    def test_trash_restore_purge(self):
        log = self.j("opt/app/logs/old.log")
        self.assertIn("确认名", self.call(op="trash", path=log, confirm="x")["error"])
        self.assertTrue(os.path.exists(log))
        self.assertIn("只读", self.call(op="trash", path=self.j("etc/hosts"), confirm="hosts")["error"])
        self.assertIn("整个", self.call(op="trash", path=self.j("opt"), confirm="opt")["error"])
        self.assertIn("受保护", self.call(op="trash", path=self.j("opt/app"), confirm="app")["error"])   # 里面有 .env：不能整体移走
        os.chmod(log, 0o640)
        r = self.call(op="trash", path=log, confirm="old.log", by="JIUCHENG")
        self.assertTrue(r["ok"])
        self.assertFalse(os.path.exists(log))
        items = self.call(op="trash_list")["items"]
        self.assertEqual([i["path"] for i in items], [log])
        self.assertIn("error", self.call(op="restore", id="../../etc"))
        self.assertTrue(self.call(op="restore", id=r["id"])["ok"])
        with open(log) as f:
            self.assertEqual(f.read(), "line\n" * 100)                      # 原样回来，权限也回来
        self.assertEqual(os.stat(log).st_mode & 0o777, 0o640)
        r = self.call(op="trash", path=self.j("opt/app/logs"), confirm="logs")
        self.assertTrue(r["ok"])
        os.makedirs(self.j("opt/app/logs"))                                    # 原位置又有了同名的：不覆盖
        self.assertIn("同名", self.call(op="restore", id=r["id"])["error"])
        self.assertIn("error", self.call(op="purge", id=r["id"], confirm="x"))
        self.assertTrue(self.call(op="purge", id=r["id"], confirm="logs")["ok"])
        self.assertEqual(self.call(op="trash_list")["items"], [])
        with open(self.j("audit.log")) as f:
            audit = [json.loads(l) for l in f]
        self.assertEqual([a["op"] for a in audit if a["ok"]], ["trash", "restore", "trash", "purge"])
        self.assertTrue(any(not a["ok"] and a["op"] == "trash" for a in audit))   # 被拒的也记
        self.assertEqual(audit[-1]["path"], r["id"])

    def test_sqlite_readonly_and_backup(self):
        dbs = self.call(op="db_list")["dbs"]
        db = next(d for d in dbs if d["kind"] == "sqlite")
        self.assertEqual(db["path"], os.path.realpath(self.j("opt/app/data.db")))
        self.assertEqual(self.call(op="db_tables", db=db["id"])["tables"], [{"name": "t", "rows": 42}])
        self.assertIn("error", self.call(op="db_tables", db="sqlite:" + self.j("outside/x.db")))
        self.assertIn("error", self.call(op="db_tables", db="pg:nope/x"))
        r = self.call(op="backup", db=db["id"])
        self.assertTrue(r["ok"])
        con = sqlite3.connect(r["file"])
        self.assertEqual(con.execute("select count(*) from t").fetchone()[0], 42)
        con.close()
        self.assertEqual(os.stat(r["file"]).st_mode & 0o777, 0o600)
        self.assertEqual([f["path"] for f in self.call(op="backups")["files"]], [r["file"]])
        self.assertNotIn(r["file"], [d.get("path") for d in self.call(op="db_list")["dbs"]])   # 备份不算新数据库

    def test_disk_and_size(self):
        r = self.call(op="disk")
        self.assertGreater(r["disk"]["total"], 0)
        self.assertEqual({x["path"] for x in r["roots"]}, {os.path.realpath(self.j(p)) for p in ("opt", "etc", "backups")})
        s = self.call(op="size", path=self.j("opt/app"))
        self.assertIn("logs", [c["name"] for c in s["children"]])

    def test_cloud_api(self):
        from opcsuperagent.cloud import build, make_handler
        from opcsuperagent.maint import Maint
        from http.server import ThreadingHTTPServer
        import threading
        data = tempfile.mkdtemp()
        os.environ["OPC_MAINT_CONFIG"] = self.cfg
        try:
            e, ch, hub = build(data, "agent-t", router="mock")
            e.maint = Maint([sys.executable, HELPER])
            srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(e, ch, hub, "owner-t"))
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            base = f"http://127.0.0.1:{srv.server_address[1]}/panel/api/maint/"

            def req(path, body=None, token="owner-t"):
                r = urllib.request.Request(base + path, data=json.dumps(body).encode() if body is not None else None,
                                           headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
                with urllib.request.urlopen(r, timeout=30) as f:
                    b = f.read()
                    return json.loads(b) if f.headers.get_content_type() == "application/json" else b
            with self.assertRaises(urllib.error.HTTPError) as cm:
                req("status", token="wrong")
            self.assertEqual(cm.exception.code, 401)
            self.assertTrue(req("status")["installed"])
            self.assertEqual(len(req("call", {"op": "ls", "path": self.j("opt/app")})["entries"]), 4)
            with self.assertRaises(urllib.error.HTTPError) as cm:              # 慢操作不能直接调
                req("call", {"op": "disk"})
            self.assertEqual(cm.exception.code, 400)
            r = req("job", {"op": "disk"})
            job = r["job"]                                                  # 轮询结果里不带 job 号，先记下来
            for _ in range(60):
                if r.get("done"):
                    break
                time.sleep(0.5)
                r = req("job/" + job)
            self.assertGreater(r["result"]["disk"]["total"], 0)
            self.assertTrue(req("job", {"op": "disk"})["cached_at"])            # 第二次走缓存
            self.assertEqual(req("download?path=" + urllib.request.quote(self.j("opt/app/logs/old.log"))), b"line\n" * 100)
            with self.assertRaises(urllib.error.HTTPError):
                req("download?path=" + urllib.request.quote(self.j("opt/app/.env")))
            r = req("call", {"op": "trash", "path": self.j("opt/app/logs/old.log"), "confirm": "old.log", "by": "冒充的人"})
            self.assertTrue(r["ok"])
            self.assertEqual(r["item"]["by"], "JIUCHENG")                          # by 由中台填，前端说了不算
            srv.shutdown()
            e.close()
        finally:
            os.environ.pop("OPC_MAINT_CONFIG", None)
            shutil.rmtree(data, ignore_errors=True)


class NotInstalled(unittest.TestCase):
    def test_missing_helper(self):
        from opcsuperagent.maint import Maint
        m = Maint(["sudo", "-n", "/nonexistent/opc-maint"])
        m.available = lambda: False
        code, r = m.api("status", "GET", b"", {}, "me")
        self.assertEqual(code, 200)
        self.assertFalse(r["installed"])
        self.assertIn("部署", r["error"])


if __name__ == "__main__":
    unittest.main()
