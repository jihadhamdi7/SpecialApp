# -*- coding: utf-8 -*-
"""درع — حاجب إعلانات لويندوز عبر ملف hosts (يعمل مع كل المتصفحات والبرامج).
الفكرة: يوجّه نطاقات الإعلانات المعروفة إلى 0.0.0.0 فلا يصلها أي اتصال.
لا يلمس شيئاً خارج قسمه في ملف hosts، ويحتفظ بنسخة أصلية للاستعادة."""
import ctypes, json, os, re, socket, subprocess, sys, threading, time, urllib.request
from pathlib import Path

APP = "AdShield"
HOSTS = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "drivers" / "etc" / "hosts"
DATA = Path(os.environ.get("PROGRAMDATA", str(Path.home()))) / APP
BEGIN = "# >>> AdShield BEGIN - managed automatically, do not edit this section"
END = "# <<< AdShield END"
MAX_DOMAINS = 60000
MAX_DOWNLOAD = 15 * 1024 * 1024

LISTS = {  # قوائم عامة معروفة (تُحمَّل من مصادرها ولا تُعاد توزيعها)
    "adaway": ("AdAway — إعلانات المواقع والتطبيقات", "https://adaway.org/hosts.txt"),
    "peterlowe": ("Peter Lowe — خوادم الإعلانات", "https://pgl.yoyo.org/adservers/serverlist.php?hostformat=hosts&showintro=0&mimetype=plaintext"),
    "stevenblack": ("StevenBlack — قائمة كبيرة جداً (قد تبطئ الحاسوب)", "https://raw.githubusercontent.com/StevenBlack/hosts/master/hosts"),
}
BUILTIN = """doubleclick.net ad.doubleclick.net static.doubleclick.net m.doubleclick.net stats.g.doubleclick.net securepubads.g.doubleclick.net
googleadservices.com partner.googleadservices.com googlesyndication.com pagead2.googlesyndication.com tpc.googlesyndication.com adservice.google.com 2mdn.net
adnxs.com ib.adnxs.com rubiconproject.com criteo.com criteo.net taboola.com outbrain.com scorecardresearch.com quantserve.com moatads.com
adsrvr.org amazon-adsystem.com advertising.com openx.net smartadserver.com casalemedia.com adform.net serving-sys.com bidswitch.net
popads.net propellerads.com adsterra.com exoclick.com ads.yahoo.com adtechus.com lijit.com sharethrough.com yieldmo.com 33across.com contextweb.com
an.facebook.com pubmatic.com media.net adcolony.com applovin.com unityads.unity3d.com ads.mopub.com""".split()

POPUPS = """popads.net popcash.net propellerads.com propellerclick.com monetag.com oclasrv.com onclickalgo.com onclickmega.com
adsterra.com exoclick.com exosrv.com exdynsrv.com juicyads.com trafficjunky.com clickadu.com hilltopads.net adcash.com mgid.com
adskeeper.com revcontent.com zeropark.com adsco.re ad-maven.com admaven.com richads.com bidvertiser.com a-ads.com adspyglass.com
evadav.com tsyndicate.com popmyads.com""".split()   # شبكات النوافذ المنبثقة والتحويلات إلى صفحات الإعلانات
GATES = "adf.ly linkvertise.com ouo.io shorte.st bc.vc adfoc.us sh.st exe.io link-to.net".split()   # بوابات الروابط الإعلانية (اختيارية)

# لا نحظر هذه أبداً (تعطّل ويندوز أو التحديثات أو اختبار الاتصال)
PROTECTED = ("localhost", "localhost.localdomain", "local", "broadcasthost", "ip6-localhost", "ip6-loopback", "0.0.0.0",
             "microsoft.com", "windowsupdate.com", "windows.com", "windows.net", "msftconnecttest.com", "msftncsi.com", "live.com",
             "office.com", "office365.com", "apple.com", "icloud.com", "github.com", "githubusercontent.com")
DOMAIN_RE = re.compile(r"^(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+(?:[a-z]{2,63}|xn--[a-z0-9-]{1,59})$")
BLOCK_IPS = {"0.0.0.0", "127.0.0.1", "::1", "::", "0"}


# ====================== المنطق (بدون واجهة) ======================
def norm(d):
    d = str(d).strip().lower()
    d = re.sub(r"^[a-z][a-z0-9+.-]*://", "", d).split("/")[0].split("?")[0]
    if d.count(":") == 1:
        d = d.split(":")[0]            # يزيل المنفذ
    return d.rstrip(".")


def expand_block(d):
    """حظر موقع يدوياً يشمل نسخة www أيضاً (ملف hosts لا يدعم الرموز البديلة)."""
    d = norm(d)
    if not DOMAIN_RE.match(d) or is_protected(d):
        return []
    return [d] if d.startswith("www.") else [d, "www." + d]


def valid(d):
    return bool(DOMAIN_RE.match(d)) and not is_protected(d)


def is_protected(d):
    return any(d == p or d.endswith("." + p) for p in PROTECTED)


def parse_list(text):
    """يقرأ صيغة hosts أو قائمة نطاقات بسيطة أو ||domain^ ويعيد مجموعة نطاقات سليمة."""
    out = []
    for line in str(text).splitlines():
        line = line.split("#", 1)[0].strip()
        if not line or line.startswith(("!", "[")):
            continue
        if line.startswith("||") and "^" in line:
            cand = [line[2:].split("^", 1)[0]]
        else:
            parts = line.split()
            if len(parts) >= 2 and re.match(r"^[0-9a-fA-F:.]+$", parts[0]):
                if parts[0] not in BLOCK_IPS:
                    continue
                cand = parts[1:]
            elif len(parts) == 1:
                cand = parts
            else:
                continue
        for c in cand:
            c = norm(c)
            if valid(c):
                out.append(c)
    return out


def build_domains(ordered_lists, allow=(), block=(), cap=MAX_DOMAINS):
    """ينسّق القوائم حسب الأولوية، يزيل المكرر والمستثنى، ويطبّق السقف. يعيد (قائمة، هل قُطعت؟)."""
    allow = [norm(a) for a in allow if norm(a)]
    seen, res = set(), []
    for lst in list(ordered_lists) + [list(block)]:
        for d in lst:
            d = norm(d)
            if d in seen or not valid(d):
                continue
            if any(d == a or d.endswith("." + a) for a in allow):
                continue
            seen.add(d); res.append(d)
    return res[:cap], len(res) > cap


def render_block(domains, nl="\n"):
    return nl.join([BEGIN] + [f"0.0.0.0 {d}" for d in domains] + [END]) + nl


def split_block(text):
    """يعيد (قبل، قسم_درع أو None، بعد). يرفع ValueError إن كانت العلامات تالفة."""
    b, e = text.find(BEGIN), text.find(END)
    if b < 0 and e < 0:
        return text, None, ""
    if b < 0 or e < 0 or e < b:
        raise ValueError("علامات قسم درع في ملف hosts تالفة. لم أغيّر شيئاً.")
    e_end = e + len(END)
    while e_end < len(text) and text[e_end] in "\r\n":
        e_end += 1
        if text[e_end - 1] == "\n":
            break
    return text[:b], text[b:e_end], text[e_end:]


def _read(path):
    return Path(path).read_bytes().decode("latin-1")        # lossless: لا نفسد أي محتوى آخر


def _write(path, text):
    Path(path).write_bytes(text.encode("latin-1"))


def _nl(text):
    return "\r\n" if "\r\n" in text else ("\r\n" if os.name == "nt" and not text else "\n")


def backup_once(hosts=HOSTS, data=DATA):
    data = Path(data); data.mkdir(parents=True, exist_ok=True)
    bk = data / "hosts.original"
    if not bk.exists():
        bk.write_bytes(Path(hosts).read_bytes())
    return bk


def apply_block(domains, hosts=HOSTS, data=DATA):
    try:
        backup_once(hosts, data)
        text = _read(hosts)
        before, _old, after = split_block(text)
        nl = _nl(text)
        if before and not before.endswith(("\n", "\r")):
            before += nl
        _write(hosts, before + render_block(domains, nl) + after)
    except PermissionError:
        raise PermissionError("تعذر تعديل ملف hosts. شغّل البرنامج كمسؤول، وقد يكون برنامج الحماية يمنع التعديل.")
    return len(domains)


def remove_block(hosts=HOSTS):
    try:
        text = _read(hosts)
        before, old, after = split_block(text)
        if old is None:
            return False
        _write(hosts, before + after)
        return True
    except PermissionError:
        raise PermissionError("تعذر تعديل ملف hosts. شغّل البرنامج كمسؤول.")


def status(hosts=HOSTS):
    try:
        _b, blk, _a = split_block(_read(hosts))
    except (ValueError, OSError):
        return {"enabled": False, "count": 0, "damaged": True}
    if blk is None:
        return {"enabled": False, "count": 0}
    return {"enabled": True, "count": sum(1 for l in blk.splitlines() if l.startswith("0.0.0.0 "))}


def restore_original(hosts=HOSTS, data=DATA):
    bk = Path(data) / "hosts.original"
    if not bk.exists():
        raise FileNotFoundError("لا توجد نسخة أصلية محفوظة.")
    try:
        Path(hosts).write_bytes(bk.read_bytes())
    except PermissionError:
        raise PermissionError("تعذر استعادة الملف. شغّل البرنامج كمسؤول.")


def flush_dns():
    try:
        subprocess.run(["ipconfig", "/flushdns"], capture_output=True, timeout=15, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except Exception:
        pass


def is_admin():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def check_blocked(resolver=socket.gethostbyname, host="doubleclick.net"):
    try:
        ip = resolver(host)
    except OSError:
        return True            # لا يُحَل أصلاً = محجوب
    return ip in ("0.0.0.0", "127.0.0.1")


# ---- الإعدادات والقوائم المحفوظة ----
DEFAULT_CFG = {"lists": {"adaway": True, "peterlowe": True, "stevenblack": False}, "gates": False, "allow": [], "block": [], "updated": ""}


def load_cfg(data=DATA):
    cfg = json.loads(json.dumps(DEFAULT_CFG))
    try:
        c = json.loads((Path(data) / "config.json").read_text(encoding="utf-8"))
        cfg["lists"].update(c.get("lists", {}))
        for k in ("allow", "block"):
            cfg[k] = [norm(x) for x in c.get(k, []) if norm(x)]
        cfg["updated"] = c.get("updated", "")
        cfg["gates"] = bool(c.get("gates", False))
    except Exception:
        pass
    return cfg


def save_cfg(cfg, data=DATA):
    Path(data).mkdir(parents=True, exist_ok=True)
    (Path(data) / "config.json").write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")


def fetch_text(url, timeout=30):
    req = urllib.request.Request(url, headers={"User-Agent": "AdShield/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = r.read(MAX_DOWNLOAD + 1)
    if len(data) > MAX_DOWNLOAD:
        raise ValueError("القائمة أكبر من الحد المسموح")
    return data.decode("utf-8", "replace")


def update_lists(cfg, data=DATA, urls=None, log=print):
    """يحمّل القوائم المفعّلة ويحفظها. فشل قائمة لا يوقف الباقي. يعيد {اسم: عدد النطاقات}."""
    ld = Path(data) / "lists"; ld.mkdir(parents=True, exist_ok=True)
    res = {}
    for key, (title, url) in LISTS.items():
        if not cfg["lists"].get(key):
            continue
        try:
            txt = fetch_text((urls or {}).get(key, url))
            doms = parse_list(txt)
            if not doms:
                raise ValueError("لا نطاقات صالحة في القائمة")
            (ld / f"{key}.txt").write_text("\n".join(doms), encoding="utf-8")
            res[key] = len(doms); log(f"✔ {title}: {len(doms):,} نطاق")
        except Exception as e:
            log(f"✘ {title}: تعذر التحميل ({e})")
    if res:
        cfg["updated"] = time.strftime("%Y-%m-%d %H:%M"); save_cfg(cfg, data)
    return res


def collect(cfg, data=DATA):
    """القوائم بالترتيب: المدمجة ثم الصغيرة ثم المخصصة ثم الكبيرة، ثم يطبّق الاستثناءات والسقف."""
    ld = Path(data) / "lists"
    def cached(k):
        try: return (ld / f"{k}.txt").read_text(encoding="utf-8").split()
        except OSError: return []
    order = [list(BUILTIN), list(POPUPS)]
    if cfg.get("gates"): order.append(list(GATES))
    for k in ("adaway", "peterlowe"):
        if cfg["lists"].get(k): order.append(cached(k))
    order.append(list(cfg["block"]))
    if cfg["lists"].get("stevenblack"): order.append(cached("stevenblack"))
    return build_domains(order, cfg["allow"], [], MAX_DOMAINS)


# ====================== الواجهة ======================
def run_gui():
    import tkinter as tk
    from tkinter import ttk
    BG, CARD, FG, MUTED, ACC, OKC, BADC = "#0b0d22", "#151833", "#f2f3ff", "#a2a7c9", "#6d4aff", "#2ee59d", "#ff6b6b"
    root = tk.Tk(); root.title("درع 1.1 — حاجب الإعلانات"); root.configure(bg=BG); root.geometry("500x640"); root.minsize(460, 560)
    st = ttk.Style(root); st.theme_use("clam")
    st.configure("TFrame", background=BG); st.configure("Card.TFrame", background=CARD)
    st.configure("TLabel", background=CARD, foreground=FG, font=("Tahoma", 10)); st.configure("M.TLabel", background=CARD, foreground=MUTED, font=("Tahoma", 9))
    st.configure("TCheckbutton", background=CARD, foreground=FG, font=("Tahoma", 10)); st.map("TCheckbutton", background=[("active", CARD)])
    st.configure("TButton", font=("Tahoma", 10), padding=8, background="#23274a", foreground=FG, borderwidth=0); st.map("TButton", background=[("active", "#2f3466")])
    st.configure("Go.TButton", background=ACC, foreground="#fff", font=("Tahoma", 12, "bold"), padding=12); st.map("Go.TButton", background=[("active", "#7d5dff")])
    cfg = load_cfg()
    logbox = tk.Text(root, height=7, bg=CARD, fg=MUTED, bd=0, font=("Consolas", 9), wrap="word"); logbox.pack(side="bottom", fill="x", padx=14, pady=(4, 12)); logbox.configure(state="disabled")
    def log(m):
        def w():
            logbox.configure(state="normal"); logbox.insert("end", m + "\n"); logbox.see("end"); logbox.configure(state="disabled")
        root.after(0, w)
    tk.Label(root, text="🛡 درع", bg=BG, fg=FG, font=("Tahoma", 22, "bold")).pack(anchor="e", padx=16, pady=(12, 0))
    tk.Label(root, text="يمنع نطاقات الإعلانات في كل المتصفحات والبرامج", bg=BG, fg=MUTED, font=("Tahoma", 10)).pack(anchor="e", padx=16)
    card = ttk.Frame(root, style="Card.TFrame", padding=14); card.pack(fill="x", padx=14, pady=8)
    statlbl = tk.Label(card, text="", bg=CARD, fg=FG, font=("Tahoma", 13, "bold")); statlbl.pack(anchor="e")
    sub = ttk.Label(card, text="", style="M.TLabel"); sub.pack(anchor="e", pady=(2, 8))
    btn = ttk.Button(card, text="", style="Go.TButton"); btn.pack(fill="x")
    def refresh_status():
        s = status()
        if s.get("damaged"): statlbl.configure(text="⚠ ملف hosts فيه خلل", fg=BADC); sub.configure(text="استعمل «استعادة الأصلي»"); btn.configure(text="تفعيل الحماية"); return
        if s["enabled"]: statlbl.configure(text=f"الحماية: مفعّلة ✔", fg=OKC); sub.configure(text=f"{s['count']:,} نطاق محظور"); btn.configure(text="إيقاف الحماية")
        else: statlbl.configure(text="الحماية: متوقفة", fg=BADC); sub.configure(text="اضغط للتفعيل"); btn.configure(text="تفعيل الحماية")
    def toggle():
        try:
            if status().get("enabled"):
                remove_block(); flush_dns(); log("تم إيقاف الحماية.")
            else:
                doms, cut = collect(cfg)
                n = apply_block(doms); flush_dns(); log(f"تم التفعيل: {n:,} نطاق." + (" (قُطعت القائمة عند الحد الأقصى)" if cut else ""))
                log("أعد تشغيل المتصفح ليأخذ التغيير.")
        except Exception as e: log("⚠ " + str(e))
        refresh_status()
    btn.configure(command=toggle)
    lc = ttk.Frame(root, style="Card.TFrame", padding=12); lc.pack(fill="x", padx=14, pady=4)
    ttk.Label(lc, text="القوائم", font=("Tahoma", 11, "bold")).pack(anchor="e")
    vars_ = {}
    for k, (title, _u) in LISTS.items():
        v = tk.BooleanVar(value=cfg["lists"].get(k, False)); vars_[k] = v
        ttk.Checkbutton(lc, text=title, variable=v).pack(anchor="e", pady=1)
    gv = tk.BooleanVar(value=cfg.get("gates", False))
    def set_gates(): cfg["gates"] = gv.get(); save_cfg(cfg); log("غيّرت خيار البوابات. أوقف الحماية ثم فعّلها ليُطبَّق.")
    ttk.Checkbutton(lc, text="حظر بوابات الروابط الإعلانية (adf.ly وlinkvertise…) — قد يمنع فتح روابط تمر بها", variable=gv, command=set_gates).pack(anchor="e", pady=1)
    updlbl = ttk.Label(lc, text="آخر تحديث: " + (cfg["updated"] or "لم يتم بعد"), style="M.TLabel"); updlbl.pack(anchor="e", pady=(4, 2))
    def do_update():
        for k, v in vars_.items(): cfg["lists"][k] = v.get()
        save_cfg(cfg); log("جارٍ تحميل القوائم…")
        def job():
            res = update_lists(cfg, log=log)
            root.after(0, lambda: updlbl.configure(text="آخر تحديث: " + (cfg["updated"] or "لم يتم بعد")))
            if res and status().get("enabled"):
                try:
                    doms, _ = collect(cfg); apply_block(doms); flush_dns(); log("طُبّقت القوائم الجديدة.")
                except Exception as e: log("⚠ " + str(e))
                root.after(0, refresh_status)
        threading.Thread(target=job, daemon=True).start()
    ttk.Button(lc, text="⬇ تحديث القوائم الآن", command=do_update).pack(fill="x", pady=(4, 0))
    ec = ttk.Frame(root, style="Card.TFrame", padding=12); ec.pack(fill="x", padx=14, pady=4)
    ttk.Label(ec, text="موقع لا يعمل؟ استثنِه، أو احظر موقعاً بنفسك", style="M.TLabel").pack(anchor="e")
    row = ttk.Frame(ec, style="Card.TFrame"); row.pack(fill="x", pady=4)
    ent = ttk.Entry(row, justify="left"); ent.pack(side="right", fill="x", expand=True, padx=(0, 6))
    def edit(kind):
        d = norm(ent.get())
        if not DOMAIN_RE.match(d): log("اكتب نطاقاً صحيحاً مثل example.com"); return
        other = "block" if kind == "allow" else "allow"
        for x in (expand_block(d) if kind == "block" else [d]):
            if x in cfg[other]: cfg[other].remove(x)
            if x not in cfg[kind]: cfg[kind].append(x)
        save_cfg(cfg); ent.delete(0, "end")
        log(("استُثني: " if kind == "allow" else "سيُحظر: ") + d + " — اضغط إيقاف ثم تفعيل لتطبيقه.")
    ttk.Button(row, text="حظر", command=lambda: edit("block")).pack(side="left", padx=(4, 0))
    ttk.Button(row, text="استثناء", command=lambda: edit("allow")).pack(side="left")
    ttk.Label(root, text="النوافذ المنبثقة داخل الصفحات (عند الضغط على «تحميل»): استعمل Firefox مع uBlock Origin أو متصفح Brave.", background=BG, foreground=MUTED, font=("Tahoma", 9), wraplength=440, justify="right").pack(anchor="e", padx=16, pady=(2, 0))
    bt = ttk.Frame(root); bt.pack(fill="x", padx=14, pady=4)
    def test():
        log("🧪 الحجب يعمل (doubleclick.net محجوب)." if check_blocked() else "🧪 doubleclick.net غير محجوب. فعّل الحماية وأعد تشغيل المتصفح.")
    def restore():
        try: restore_original(); flush_dns(); log("تمت استعادة ملف hosts الأصلي.")
        except Exception as e: log("⚠ " + str(e))
        refresh_status()
    ttk.Button(bt, text="🧪 اختبار", command=test).pack(side="right", expand=True, fill="x", padx=(4, 0))
    ttk.Button(bt, text="↩ استعادة الأصلي", command=restore).pack(side="left", expand=True, fill="x")
    if not is_admin(): log("⚠ البرنامج ليس مشغّلاً كمسؤول: اضغط عليه بزر الفأرة الأيمن ثم «تشغيل كمسؤول».")
    refresh_status(); root.mainloop()


if __name__ == "__main__":
    run_gui()
