# اختبارات المنطق على ملف hosts تجريبي (لا يلمس ملف ويندوز الحقيقي): python test_adshield.py
import http.server, json, os, socketserver, sys, tempfile, threading, time
try: sys.stdout.reconfigure(encoding="utf-8")   # يمنع تعطل الطباعة العربية على ويندوز
except Exception: pass
from pathlib import Path
import adshield as A

ok_n = bad_n = 0
def ok(c, m):
    global ok_n, bad_n
    if c: ok_n += 1; print("✔", m)
    else: bad_n += 1; print("✘", m)

tmp = Path(tempfile.mkdtemp()); data = tmp / "data"; hosts = tmp / "hosts"

# ---- 1) قراءة القوائم ----
txt = """# comment
127.0.0.1 localhost
0.0.0.0 Ads.Example.com tracker.example.net   # two on one line
127.0.0.1 doubleclick.net
192.168.1.5 myserver.lan
0.0.0.0 localhost.localdomain
||adnxs.com^
plainlist.example.org
not a domain line here
0.0.0.0 bad_domain.com
0.0.0.0 -bad.com
0.0.0.0 windowsupdate.com
0.0.0.0 sub.microsoft.com
! adblock comment
[Adblock Plus 2.0]
0.0.0.0 xn--p1ai.xn--p1ai
"""
got = A.parse_list(txt)
ok({"ads.example.com", "tracker.example.net", "doubleclick.net", "adnxs.com", "plainlist.example.org"} <= set(got), "parses hosts format, several names per line, ||domain^ and plain lists")
ok("localhost" not in got and "myserver.lan" not in got and "localhost.localdomain" not in got, "ignores localhost and entries pointing to real IPs")
ok("bad_domain.com" not in got and "-bad.com" not in got and "not" not in got, "rejects malformed names")
ok("windowsupdate.com" not in got and "sub.microsoft.com" not in got, "never blocks Windows / Microsoft update and connectivity domains")
ok("ads.example.com" in got and got.count("ads.example.com") == 1, "names are lower-cased")
for d, exp in [("example.com", True), ("a.b.example.co.uk", True), ("localhost", False), ("foo", False), ("a_b.com", False), (".com", False), ("1.2.3.4", False), ("x" * 64 + ".com", False), ("github.com", False), ("raw.githubusercontent.com", False)]:
    ok(A.valid(d) == exp, f"valid({d!r}) == {exp}")
ok(A.norm("https://www.Site.com:8080/path?x=1") == "www.site.com" and A.norm("Site.com.") == "site.com", "user input is cleaned (scheme, port, path, case)")

# ---- 2) بناء القائمة ----
doms, cut = A.build_domains([["a.com", "b.com", "c.com"], ["b.com", "d.com"]], allow=["c.com"], block=["e.com", "bad_one"])
ok(doms == ["a.com", "b.com", "d.com", "e.com"] and not cut, "merge keeps order, removes duplicates, exceptions and invalid custom entries")
doms, _ = A.build_domains([["ads.site.com", "site.com", "other.com"]], allow=["site.com"])
ok(doms == ["other.com"], "allowing a site also allows its subdomains")
doms, cut = A.build_domains([[f"d{i}.example.com" for i in range(10)]], cap=5)
ok(len(doms) == 5 and cut, "cap is enforced and reported")
t0 = time.time(); big = [f"host{i}.ads{i % 500}.example.com" for i in range(100000)]
doms, cut = A.build_domains([big]); blk = A.render_block(doms)
ok(len(doms) == A.MAX_DOMAINS and cut and time.time() - t0 < 3, f"100,000 domains processed in {time.time()-t0:.2f}s and capped at {A.MAX_DOMAINS:,}")

# ---- 3) ملف hosts: تطبيق/إزالة بدون إتلاف ----
orig = b"# Copyright (c) Microsoft\r\n127.0.0.1       localhost\r\n10.0.0.7  mynas.home   # my own entry\r\n# \xd8\xa8\xd8\xb9\xd8\xb6 \xd8\xb9\xd8\xb1\xd8\xa8\xd9\x8a comment\r\n"
hosts.write_bytes(orig)
A.apply_block(["ads.one.com", "ads.two.com"], hosts, data)
after = hosts.read_bytes()
ok(after.startswith(orig), "everything that was already in hosts is kept byte-for-byte")
ok(b"0.0.0.0 ads.one.com\r\n" in after and b"\n" not in after.replace(b"\r\n", b""), "our lines use the file's own line endings (CRLF)")
ok((data / "hosts.original").read_bytes() == orig, "an untouched backup of the original is saved first")
A.apply_block(["ads.three.com"], hosts, data)
after2 = hosts.read_bytes()
ok(after2.count(A.BEGIN.encode()) == 1 and b"ads.one.com" not in after2 and b"ads.three.com" in after2 and after2.startswith(orig), "applying again replaces the section (never duplicates)")
ok(A.status(hosts) == {"enabled": True, "count": 1}, "status reports enabled + count")
ok(A.remove_block(hosts) is True and hosts.read_bytes() == orig, "turning off restores the exact original bytes")
ok(A.remove_block(hosts) is False, "turning off twice is harmless")
ok(A.status(hosts) == {"enabled": False, "count": 0}, "status reports disabled")
# بدون سطر جديد في آخر الملف + ملف فارغ + BOM
hosts.write_bytes(b"127.0.0.1 localhost"); A.apply_block(["x.example.com"], hosts, tmp / "d2")
ok(hosts.read_bytes().startswith(b"127.0.0.1 localhost\n") and b"x.example.com" in hosts.read_bytes(), "file without a final newline is handled")
hosts.write_bytes(b""); A.apply_block(["y.example.com"], hosts, tmp / "d3"); ok(b"y.example.com" in hosts.read_bytes(), "empty hosts file is handled")
hosts.write_bytes(b"\xef\xbb\xbf127.0.0.1 localhost\r\n"); A.apply_block(["z.example.com"], hosts, tmp / "d4")
ok(hosts.read_bytes().startswith(b"\xef\xbb\xbf127.0.0.1 localhost"), "UTF-8 BOM is preserved")
# علامات تالفة
bad = b"127.0.0.1 localhost\n" + A.BEGIN.encode() + b"\n0.0.0.0 a.com\n"
hosts.write_bytes(bad)
try: A.apply_block(["q.example.com"], hosts, tmp / "d5"); raised = False
except ValueError: raised = True
ok(raised and hosts.read_bytes() == bad, "damaged markers -> refuses and leaves the file untouched")
ok(A.status(hosts).get("damaged") is True, "status flags the damaged file")
# استعادة النسخة الأصلية
hosts.write_bytes(b"garbage"); A.restore_original(hosts, data)
ok(hosts.read_bytes() == orig, "restore_original brings back the saved original")
try: A.restore_original(hosts, tmp / "nodata"); r = False
except FileNotFoundError: r = True
ok(r, "restore without a backup gives a clear error")
os.chmod(hosts, 0o444)
try:
    if os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() != 0):
        try: A.apply_block(["w.example.com"], hosts, data); denied = False
        except PermissionError as e: denied = "مسؤول" in str(e)
        ok(denied, "read-only / no-permission -> clear Arabic message")
    else: ok(True, "(running as root: permission test skipped)")
finally: os.chmod(hosts, 0o666)

# ---- 4) الحجب ----
ok(A.check_blocked(lambda h: "0.0.0.0") and A.check_blocked(lambda h: "127.0.0.1") and not A.check_blocked(lambda h: "142.250.1.1"), "check_blocked recognises a blocked domain")
def boom(h): raise OSError("nx")
ok(A.check_blocked(boom), "an unresolvable ad domain counts as blocked")

# ---- 5) الإعدادات والتحميل ----
cfg = A.load_cfg(tmp / "cfgdir"); ok(cfg["lists"]["adaway"] and not cfg["lists"]["stevenblack"] and cfg["allow"] == [], "default settings: the two small lists on, the huge one off")
cfg["allow"] = ["https://Good.com/x", ""]; cfg["block"] = ["Evil.net"]; A.save_cfg(cfg, tmp / "cfgdir")
c2 = A.load_cfg(tmp / "cfgdir"); ok(c2["allow"] == ["good.com"] and c2["block"] == ["evil.net"], "settings are saved and cleaned")
class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self):
        if self.path == "/adaway": body = b"# AdAway\n127.0.0.1 localhost\n127.0.0.1 ads.adaway-test.com\n127.0.0.1 tracker.adaway-test.net\n"
        elif self.path == "/pl": body = b"127.0.0.1 pl1.example.org\n127.0.0.1 pl2.example.org\n"
        elif self.path == "/empty": body = b"# nothing useful here\n"
        elif self.path == "/huge": body = b"x" * (A.MAX_DOWNLOAD + 10)
        else: self.send_response(404); self.end_headers(); return
        self.send_response(200); self.end_headers(); self.wfile.write(body)
srv = socketserver.TCPServer(("127.0.0.1", 0), H); threading.Thread(target=srv.serve_forever, daemon=True).start()
base = f"http://127.0.0.1:{srv.server_address[1]}"
cfg = A.load_cfg(tmp / "u"); cfg["lists"]["stevenblack"] = True; logs = []
res = A.update_lists(cfg, tmp / "u", {"adaway": base + "/adaway", "peterlowe": base + "/pl", "stevenblack": base + "/huge"}, logs.append)
ok(res == {"adaway": 2, "peterlowe": 2} and any("stevenblack" in l.lower() or "StevenBlack" in l for l in logs if l.startswith("✘")), "good lists are saved; one failing/oversized list does not stop the rest")
ok((tmp / "u" / "lists" / "adaway.txt").exists() and cfg["updated"], "downloaded lists are cached and the update time recorded")
res = A.update_lists(cfg, tmp / "u2", {"adaway": base + "/empty", "peterlowe": base + "/missing", "stevenblack": base + "/missing"}, logs.append)
ok(res == {}, "empty list / 404 -> nothing saved, no crash")
cfg["lists"]["stevenblack"] = False; cfg["block"] = ["my-evil.example.com"]; cfg["allow"] = ["tracker.adaway-test.net"]
doms, cut = A.collect(cfg, tmp / "u")
ok("ads.adaway-test.com" in doms and "pl1.example.org" in doms and "my-evil.example.com" in doms and "doubleclick.net" in doms, "collect = built-in + downloaded + your own blocks")
ok("tracker.adaway-test.net" not in doms, "your exceptions are removed from the final list")
doms2, _ = A.collect(A.load_cfg(tmp / "empty"), tmp / "nothing-cached")
ok(len(doms2) > 40 and "doubleclick.net" in doms2, "with no downloads and no internet, the built-in list still protects")
ok(all(A.valid(d) for d in A.BUILTIN), "every built-in domain is valid and not protected")
srv.shutdown()

# ---- 6) النسخة 1.1: شبكات النوافذ المنبثقة، البوابات، وحظر www ----
ok(all(A.valid(d) for d in A.POPUPS) and len(A.POPUPS) >= 25, f"popup/redirect networks list is valid ({len(A.POPUPS)} domains)")
ok(all(A.valid(d) for d in A.GATES), f"link-gate list is valid ({len(A.GATES)} domains)")
cfg = A.load_cfg(tmp / "v11"); doms, _ = A.collect(cfg, tmp / "v11")
ok("popads.net" in doms and "propellerads.com" in doms and "exoclick.com" in doms, "popup networks are blocked by default, even with no downloaded list")
ok("adf.ly" not in doms and "linkvertise.com" not in doms, "link gates are NOT blocked by default (they would break download links)")
cfg["gates"] = True; doms, _ = A.collect(cfg, tmp / "v11"); ok("adf.ly" in doms and "linkvertise.com" in doms, "turning the gates switch on blocks them")
A.save_cfg(cfg, tmp / "v11"); ok(A.load_cfg(tmp / "v11")["gates"] is True, "the gates switch is saved")
cfg["allow"] = ["adf.ly"]; doms, _ = A.collect(cfg, tmp / "v11"); ok("adf.ly" not in doms, "an exception still wins over the gates switch")
ok(A.expand_block("https://Evil-Redirect.com/path?x=1") == ["evil-redirect.com", "www.evil-redirect.com"], "blocking a pasted URL also blocks its www. version")
ok(A.expand_block("www.site.com") == ["www.site.com"] and A.expand_block("windowsupdate.com") == [] and A.expand_block("not a domain") == [], "protected / invalid input is refused")
print(f"\n{ok_n} passed, {bad_n} failed"); sys.exit(1 if bad_n else 0)
