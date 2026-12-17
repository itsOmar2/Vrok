"""Vrok - one-click Minecraft server manager."""
import json, os, platform, queue, re, shutil, socket, subprocess, tarfile, threading, zipfile
from tkinter import filedialog, messagebox

import customtkinter as ctk
import requests

APP = "Vrok"
CFG = os.path.join(os.path.expanduser("~"), ".vrok.json")
UA = {"User-Agent": "Vrok/1.0 (minecraft server manager)"}
PAPER = "https://api.papermc.io/v2/projects/paper"
MODRINTH = "https://api.modrinth.com/v2"
NO_WIN = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0

ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("green")


# ---------- helpers ----------
def load_cfg():
    try:
        with open(CFG) as f:
            return json.load(f)
    except Exception:
        return {}


def save_cfg(c):
    with open(CFG, "w") as f:
        json.dump(c, f)


def jget(url, **kw):
    r = requests.get(url, headers=UA, timeout=30, **kw)
    r.raise_for_status()
    return r.json()


def download(url, dest, cb=None):
    with requests.get(url, headers=UA, stream=True, timeout=60) as r:
        r.raise_for_status()
        total, done = int(r.headers.get("content-length", 0)), 0
        with open(dest, "wb") as f:
            for chunk in r.iter_content(1 << 16):
                f.write(chunk)
                done += len(chunk)
                if cb and total:
                    cb(done / total)


def paper_latest(version=None):
    versions = jget(PAPER)["versions"]
    if not version:
        stable = [v for v in versions if re.fullmatch(r"\d+(\.\d+)+", v)]
        version = (stable or versions)[-1]
    builds = jget(f"{PAPER}/versions/{version}/builds")["builds"]
    good = [b for b in builds if b.get("channel") == "default"] or builds
    b = good[-1]
    name = b["downloads"]["application"]["name"]
    return version, b["build"], f"{PAPER}/versions/{version}/builds/{b['build']}/downloads/{name}"


def find_java(base):
    exe = "java.exe" if os.name == "nt" else "java"
    for root, _, files in os.walk(os.path.join(base, "java")):
        if exe in files and os.path.basename(root) == "bin":
            return os.path.join(root, exe)
    return None


def install_java(base, cb):
    osname = {"Windows": "windows", "Darwin": "mac"}.get(platform.system(), "linux")
    arch = "aarch64" if platform.machine().lower() in ("arm64", "aarch64") else "x64"
    jdir = os.path.join(base, "java")
    os.makedirs(jdir, exist_ok=True)
    last = None
    for ver in (25, 21):
        try:
            url = f"https://api.adoptium.net/v3/binary/latest/{ver}/ga/{osname}/{arch}/jre/hotspot/normal/eclipse"
            tmp = os.path.join(base, "java_dl")
            download(url, tmp, cb)
            if zipfile.is_zipfile(tmp):
                zipfile.ZipFile(tmp).extractall(jdir)
            else:
                tarfile.open(tmp).extractall(jdir)
            os.remove(tmp)
            p = find_java(base)
            if p:
                if os.name != "nt":
                    os.chmod(p, 0o755)
                return p
        except Exception as e:
            last = e
    raise RuntimeError(f"Could not install Java: {last}")


def read_props(base):
    d = {}
    try:
        for line in open(os.path.join(base, "server.properties"), encoding="utf-8"):
            if "=" in line and not line.startswith("#"):
                k, v = line.strip().split("=", 1)
                d[k] = v
    except FileNotFoundError:
        pass
    return d


def write_props(base, updates):
    path = os.path.join(base, "server.properties")
    lines = open(path, encoding="utf-8").read().splitlines() if os.path.exists(path) else []
    seen = set()
    for i, line in enumerate(lines):
        k = line.split("=", 1)[0]
        if k in updates and not line.startswith("#"):
            lines[i] = f"{k}={updates[k]}"
            seen.add(k)
    lines += [f"{k}={v}" for k, v in updates.items() if k not in seen]
    open(path, "w", encoding="utf-8").write("\n".join(lines) + "\n")


def local_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


# ---------- app ----------
class Vrok(ctk.CTk):
    def __init__(self):
        super().__init__()
        self.title("Vrok")
        self.geometry("920x640")
        self.minsize(820, 560)
        self.cfg = load_cfg()
        self.proc = None
        self.online = set()
        self.q = queue.Queue()
        self.busy = False
        self.pub_ip = "..."
        self.build_ui()
        self.after(100, self.pump)
        self.after(500, self.refresh_all)
        threading.Thread(target=self.fetch_ip, daemon=True).start()
        self.protocol("WM_DELETE_WINDOW", self.on_close)

    # thread-safe UI calls
    def ui(self, fn, *a):
        self.q.put((fn, a))

    def pump(self):
        try:
            while True:
                fn, a = self.q.get_nowait()
                fn(*a)
        except queue.Empty:
            pass
        self.after(100, self.pump)

    @property
    def base(self):
        return self.cfg.get("folder")

    @property
    def running(self):
        return self.proc is not None and self.proc.poll() is None

    @property
    def is_setup(self):
        return bool(self.base) and os.path.exists(os.path.join(self.base, "server.jar"))

    # ---------- UI ----------
    def build_ui(self):
        head = ctk.CTkFrame(self, fg_color="transparent")
        head.pack(fill="x", padx=20, pady=(14, 0))
        ctk.CTkLabel(head, text="VROK", font=("Segoe UI", 30, "bold"), text_color="#3ddc84").pack(side="left")
        self.status = ctk.CTkLabel(head, text="● Offline", font=("Segoe UI", 15), text_color="#e5534b")
        self.status.pack(side="right")

        self.tabs = ctk.CTkTabview(self)
        self.tabs.pack(fill="both", expand=True, padx=16, pady=10)
        for t in ("Dashboard", "Players", "Plugins", "Settings"):
            self.tabs.add(t)
        self.build_dashboard(self.tabs.tab("Dashboard"))
        self.build_players(self.tabs.tab("Players"))
        self.build_plugins(self.tabs.tab("Plugins"))
        self.build_settings(self.tabs.tab("Settings"))

    def build_dashboard(self, t):
        self.big = ctk.CTkButton(t, text="▶  Create & Start Server", height=64, font=("Segoe UI", 22, "bold"),
                                 command=self.one_click)
        self.big.pack(fill="x", padx=10, pady=(10, 6))
        self.prog = ctk.CTkProgressBar(t)
        self.prog.set(0)
        self.prog.pack(fill="x", padx=10)
        self.msg = ctk.CTkLabel(t, text="Click the button. Vrok sets up everything for you.", anchor="w")
        self.msg.pack(fill="x", padx=12, pady=2)

        row = ctk.CTkFrame(t, fg_color="transparent")
        row.pack(fill="x", padx=10, pady=4)
        self.btn_stop = ctk.CTkButton(row, text="■ Stop", fg_color="#c0392b", hover_color="#992d22", command=self.stop_server)
        self.btn_stop.pack(side="left", padx=(0, 6))
        self.btn_restart = ctk.CTkButton(row, text="↻ Restart", fg_color="#7a6a00", hover_color="#5e5200", command=self.restart)
        self.btn_restart.pack(side="left", padx=6)
        self.btn_folder = ctk.CTkButton(row, text="📁 Open folder", fg_color="#34495e", command=self.open_folder)
        self.btn_folder.pack(side="left", padx=6)

        self.addr = ctk.CTkLabel(t, text="", anchor="w", justify="left", font=("Consolas", 13))
        self.addr.pack(fill="x", padx=12, pady=4)

        self.console = ctk.CTkTextbox(t, font=("Consolas", 12))
        self.console.pack(fill="both", expand=True, padx=10, pady=4)
        self.console.configure(state="disabled")
        cmd = ctk.CTkFrame(t, fg_color="transparent")
        cmd.pack(fill="x", padx=10, pady=(0, 6))
        self.cmd = ctk.CTkEntry(cmd, placeholder_text="Type a server command (e.g. say hello) and press Enter")
        self.cmd.pack(side="left", fill="x", expand=True)
        self.cmd.bind("<Return>", lambda e: self.send_cmd())
        ctk.CTkButton(cmd, text="Send", width=70, command=self.send_cmd).pack(side="left", padx=(6, 0))

    def build_players(self, t):
        top = ctk.CTkFrame(t, fg_color="transparent")
        top.pack(fill="x", padx=10, pady=8)
        self.pname = ctk.CTkEntry(top, placeholder_text="Player name")
        self.pname.pack(side="left", fill="x", expand=True)
        for txt, c, col in (("Kick", "kick", "#d68910"), ("Ban", "ban", "#c0392b"), ("OP", "op", "#2874a6")):
            ctk.CTkButton(top, text=txt, width=70, fg_color=col, command=lambda c=c: self.player_cmd(c, self.pname.get())).pack(side="left", padx=4)
        ctk.CTkLabel(t, text="Online players", anchor="w", font=("Segoe UI", 14, "bold")).pack(fill="x", padx=12)
        self.online_box = ctk.CTkScrollableFrame(t, height=150)
        self.online_box.pack(fill="x", padx=10, pady=4)
        ctk.CTkLabel(t, text="Banned players", anchor="w", font=("Segoe UI", 14, "bold")).pack(fill="x", padx=12, pady=(8, 0))
        self.banned_box = ctk.CTkScrollableFrame(t)
        self.banned_box.pack(fill="both", expand=True, padx=10, pady=4)

    def build_plugins(self, t):
        top = ctk.CTkFrame(t, fg_color="transparent")
        top.pack(fill="x", padx=10, pady=8)
        self.psearch = ctk.CTkEntry(top, placeholder_text="Search plugins (EssentialsX, WorldEdit, LuckPerms...)")
        self.psearch.pack(side="left", fill="x", expand=True)
        self.psearch.bind("<Return>", lambda e: self.search_plugins())
        ctk.CTkButton(top, text="Search", width=80, command=self.search_plugins).pack(side="left", padx=6)
        ctk.CTkLabel(t, text="Browse (installs with one click)", anchor="w", font=("Segoe UI", 14, "bold")).pack(fill="x", padx=12)
        self.results = ctk.CTkScrollableFrame(t, height=230)
        self.results.pack(fill="both", expand=True, padx=10, pady=4)
        ctk.CTkLabel(t, text="Installed", anchor="w", font=("Segoe UI", 14, "bold")).pack(fill="x", padx=12)
        self.installed = ctk.CTkScrollableFrame(t, height=110)
        self.installed.pack(fill="x", padx=10, pady=4)

    def build_settings(self, t):
        def row(label, widget_factory):
            f = ctk.CTkFrame(t, fg_color="transparent")
            f.pack(fill="x", padx=14, pady=5)
            ctk.CTkLabel(f, text=label, width=140, anchor="w").pack(side="left")
            w = widget_factory(f)
            w.pack(side="left", fill="x", expand=True)
            return w

        self.s_motd = row("Server name (MOTD)", lambda p: ctk.CTkEntry(p))
        self.s_port = row("Port", lambda p: ctk.CTkEntry(p))
        self.s_max = row("Max players", lambda p: ctk.CTkEntry(p))
        self.s_mode = row("Game mode", lambda p: ctk.CTkOptionMenu(p, values=["survival", "creative", "adventure"]))
        self.s_diff = row("Difficulty", lambda p: ctk.CTkOptionMenu(p, values=["peaceful", "easy", "normal", "hard"]))
        self.s_pirate = row("Cracked players", lambda p: ctk.CTkSwitch(p, text="Allow non-premium accounts (online-mode off)"))
        self.s_ram = row("RAM (MB)", lambda p: ctk.CTkSlider(p, from_=1024, to=16384, number_of_steps=30, command=lambda v: self.ram_lbl.configure(text=f"{int(v)} MB")))
        self.ram_lbl = ctk.CTkLabel(t, text="")
        self.ram_lbl.pack(anchor="w", padx=160)
        b = ctk.CTkFrame(t, fg_color="transparent")
        b.pack(fill="x", padx=14, pady=10)
        ctk.CTkButton(b, text="💾 Save settings", command=self.save_settings).pack(side="left", padx=(0, 8))
        ctk.CTkButton(b, text="⬆ Update server to latest", fg_color="#2874a6", command=self.update_server).pack(side="left", padx=8)
        ctk.CTkButton(b, text="📂 Change folder", fg_color="#34495e", command=self.change_folder).pack(side="left", padx=8)
        self.load_settings()

    # ---------- state refresh ----------
    def refresh_all(self):
        self.load_settings()
        self.refresh_players()
        self.refresh_installed()
        if not self.search_loaded:
            self.search_plugins()
        self.update_state()

    search_loaded = False

    def update_state(self):
        if self.running:
            self.status.configure(text="● Online", text_color="#3ddc84")
            self.big.configure(text="● Server is running", state="disabled")
        else:
            self.status.configure(text="● Offline", text_color="#e5534b")
            label = "▶  Start Server" if self.is_setup else "▶  Create & Start Server"
            self.big.configure(text=label, state="disabled" if self.busy else "normal")
        port = read_props(self.base).get("server-port", "25565") if self.base else "25565"
        self.addr.configure(text=f"Join (same Wi-Fi):   {local_ip()}:{port}\n"
                                 f"Join (internet):     {self.pub_ip}:{port}   (needs port {port} forwarded on your router)")

    def fetch_ip(self):
        try:
            self.pub_ip = requests.get("https://api.ipify.org", timeout=10).text.strip()
        except Exception:
            self.pub_ip = "unknown"
        self.ui(self.update_state)

    def log(self, text):
        self.console.configure(state="normal")
        self.console.insert("end", text.rstrip("\n") + "\n")
        self.console.see("end")
        self.console.configure(state="disabled")

    def say(self, text, p=None):
        self.msg.configure(text=text)
        if p is not None:
            self.prog.set(p)

    # ---------- one click ----------
    def one_click(self):
        if self.busy or self.running:
            return
        if not self.base:
            folder = filedialog.askdirectory(title="Choose where to put your Minecraft server")
            if not folder:
                return
            self.cfg["folder"] = os.path.join(folder, "VrokServer")
            save_cfg(self.cfg)
        os.makedirs(self.base, exist_ok=True)
        if not self.is_setup:
            if not messagebox.askyesno("Minecraft EULA", "By creating a server you agree to the Minecraft EULA:\nhttps://aka.ms/MinecraftEULA\n\nContinue?"):
                return
        self.busy = True
        self.update_state()
        threading.Thread(target=self.setup_and_start, daemon=True).start()

    def setup_and_start(self):
        try:
            base = self.base
            if not find_java(base):
                self.ui(self.say, "Downloading Java (one time)...", 0)
                install_java(base, lambda p: self.ui(self.prog.set, p))
            if not os.path.exists(os.path.join(base, "server.jar")):
                self.ui(self.say, "Finding latest Minecraft version...", 0)
                ver, build, url = paper_latest()
                self.ui(self.say, f"Downloading Minecraft {ver} server...", 0)
                download(url, os.path.join(base, "server.jar"), lambda p: self.ui(self.prog.set, p))
                self.cfg["mc_version"] = ver
                save_cfg(self.cfg)
                os.makedirs(os.path.join(base, "plugins"), exist_ok=True)
                with open(os.path.join(base, "eula.txt"), "w") as f:
                    f.write("eula=true\n")
                if not os.path.exists(os.path.join(base, "server.properties")):
                    write_props(base, {"motd": "A Vrok Minecraft Server", "server-port": "25565", "max-players": "20"})
            self.ui(self.say, "Starting server...", 1)
            self.ui(self.start_proc)
        except Exception as e:
            self.ui(self.say, f"Error: {e}", 0)
        finally:
            self.busy = False
            self.ui(self.refresh_all)

    def start_proc(self):
        java = find_java(self.base)
        ram = int(self.cfg.get("ram", 2048))
        self.online.clear()
        self.proc = subprocess.Popen([java, f"-Xmx{ram}M", "-Xms512M", "-jar", "server.jar", "nogui"],
                                     cwd=self.base, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
                                     creationflags=NO_WIN)
        threading.Thread(target=self.read_out, args=(self.proc,), daemon=True).start()
        self.update_state()

    def read_out(self, proc):
        for line in proc.stdout:
            self.ui(self.log, line)
            m = re.search(r"\]: (\w{1,16}) joined the game", line)
            if m:
                self.online.add(m.group(1))
                self.ui(self.refresh_players)
            m = re.search(r"\]: (\w{1,16}) left the game", line)
            if m:
                self.online.discard(m.group(1))
                self.ui(self.refresh_players)
            if "Done (" in line:
                self.ui(self.say, "Server is ready! Players can join.", 1)
        self.online.clear()
        self.ui(self.refresh_players)
        self.ui(self.update_state)
        self.ui(self.say, "Server stopped.", 0)

    def send(self, c):
        if self.running:
            try:
                self.proc.stdin.write(c + "\n")
                self.proc.stdin.flush()
            except Exception:
                pass

    def send_cmd(self):
        c = self.cmd.get().strip()
        if c:
            self.send(c)
            self.cmd.delete(0, "end")

    def stop_server(self):
        if self.running:
            self.say("Stopping server...")
            self.send("stop")

    def restart(self):
        if not self.running:
            return self.one_click()
        self.send("stop")

        def wait_and_start():
            try:
                self.proc.wait(timeout=60)
            except Exception:
                self.proc.kill()
            self.ui(self.start_proc)
        threading.Thread(target=wait_and_start, daemon=True).start()

    def open_folder(self):
        if self.base and os.path.isdir(self.base):
            if os.name == "nt":
                os.startfile(self.base)
            else:
                subprocess.Popen(["xdg-open", self.base])

    # ---------- players ----------
    def player_cmd(self, c, name):
        name = name.strip()
        if not name:
            return
        if not self.running:
            return messagebox.showinfo("Vrok", "Start the server first.")
        self.send(f"{c} {name}")

    def refresh_players(self):
        for w in self.online_box.winfo_children():
            w.destroy()
        for n in sorted(self.online):
            r = ctk.CTkFrame(self.online_box, fg_color="transparent")
            r.pack(fill="x", pady=2)
            ctk.CTkLabel(r, text=n, anchor="w").pack(side="left", fill="x", expand=True)
            for txt, c, col in (("Kick", "kick", "#d68910"), ("Ban", "ban", "#c0392b"), ("OP", "op", "#2874a6")):
                ctk.CTkButton(r, text=txt, width=56, height=26, fg_color=col, command=lambda c=c, n=n: self.player_cmd(c, n)).pack(side="left", padx=2)
        if not self.online:
            ctk.CTkLabel(self.online_box, text="No players online", text_color="gray").pack()
        for w in self.banned_box.winfo_children():
            w.destroy()
        banned = []
        try:
            banned = [b["name"] for b in json.load(open(os.path.join(self.base, "banned-players.json"), encoding="utf-8"))]
        except Exception:
            pass
        for n in banned:
            r = ctk.CTkFrame(self.banned_box, fg_color="transparent")
            r.pack(fill="x", pady=2)
            ctk.CTkLabel(r, text=n, anchor="w").pack(side="left", fill="x", expand=True)
            ctk.CTkButton(r, text="Unban", width=70, height=26, command=lambda n=n: (self.player_cmd("pardon", n), self.after(800, self.refresh_players))).pack(side="left")
        if not banned:
            ctk.CTkLabel(self.banned_box, text="Nobody banned", text_color="gray").pack()

    # ---------- plugins ----------
    def search_plugins(self):
        self.search_loaded = True
        q = self.psearch.get().strip()
        threading.Thread(target=self._search, args=(q,), daemon=True).start()

    def _search(self, q):
        try:
            facets = json.dumps([["project_type:plugin"], ["categories:paper"]])
            data = jget(f"{MODRINTH}/search", params={"query": q, "facets": facets, "limit": 20, "index": "relevance" if q else "downloads"})
            self.ui(self.show_results, data["hits"])
        except Exception as e:
            self.ui(self.say, f"Plugin search failed: {e}")

    def show_results(self, hits):
        for w in self.results.winfo_children():
            w.destroy()
        for h in hits:
            r = ctk.CTkFrame(self.results)
            r.pack(fill="x", pady=3, padx=2)
            info = ctk.CTkFrame(r, fg_color="transparent")
            info.pack(side="left", fill="x", expand=True, padx=8, pady=4)
            ctk.CTkLabel(info, text=h["title"], font=("Segoe UI", 13, "bold"), anchor="w").pack(fill="x")
            ctk.CTkLabel(info, text=h["description"][:90], anchor="w", text_color="gray").pack(fill="x")
            b = ctk.CTkButton(r, text="Install", width=80, command=lambda h=h: self.install_plugin(h))
            b.pack(side="right", padx=8)

    def install_plugin(self, hit):
        if not self.is_setup:
            return messagebox.showinfo("Vrok", "Create the server first (Dashboard).")
        threading.Thread(target=self._install, args=(hit,), daemon=True).start()

    def _install(self, hit):
        try:
            self.ui(self.say, f"Installing {hit['title']}...")
            pid, mc = hit["project_id"], self.cfg.get("mc_version")
            params = {"loaders": json.dumps(["paper"])}
            vs = jget(f"{MODRINTH}/project/{pid}/version", params={**params, "game_versions": json.dumps([mc])}) if mc else []
            if not vs:
                vs = jget(f"{MODRINTH}/project/{pid}/version", params=params)
            if not vs:
                raise RuntimeError("no compatible version")
            f = next((x for x in vs[0]["files"] if x.get("primary")), vs[0]["files"][0])
            os.makedirs(os.path.join(self.base, "plugins"), exist_ok=True)
            download(f["url"], os.path.join(self.base, "plugins", f["filename"]))
            self.ui(self.say, f"Installed {hit['title']}. Restart the server to load it.")
        except Exception as e:
            self.ui(self.say, f"Could not install {hit['title']}: {e}")
        self.ui(self.refresh_installed)

    def refresh_installed(self):
        for w in self.installed.winfo_children():
            w.destroy()
        d = os.path.join(self.base or "", "plugins")
        files = sorted(f for f in os.listdir(d) if f.endswith(".jar")) if os.path.isdir(d) else []
        for f in files:
            r = ctk.CTkFrame(self.installed, fg_color="transparent")
            r.pack(fill="x", pady=1)
            ctk.CTkLabel(r, text=f, anchor="w").pack(side="left", fill="x", expand=True)
            ctk.CTkButton(r, text="Remove", width=70, height=24, fg_color="#c0392b",
                          command=lambda f=f: (os.remove(os.path.join(d, f)), self.refresh_installed())).pack(side="left")
        if not files:
            ctk.CTkLabel(self.installed, text="No plugins installed", text_color="gray").pack()

    # ---------- settings ----------
    def load_settings(self):
        p = read_props(self.base) if self.base else {}
        for w, k, d in ((self.s_motd, "motd", "A Vrok Minecraft Server"), (self.s_port, "server-port", "25565"), (self.s_max, "max-players", "20")):
            w.delete(0, "end")
            w.insert(0, p.get(k, d))
        self.s_mode.set(p.get("gamemode", "survival"))
        self.s_diff.set(p.get("difficulty", "easy"))
        (self.s_pirate.select if p.get("online-mode", "true") == "false" else self.s_pirate.deselect)()
        ram = int(self.cfg.get("ram", 2048))
        self.s_ram.set(ram)
        self.ram_lbl.configure(text=f"{ram} MB")

    def save_settings(self):
        if not self.base:
            return messagebox.showinfo("Vrok", "Create the server first.")
        self.cfg["ram"] = int(self.s_ram.get())
        save_cfg(self.cfg)
        write_props(self.base, {"motd": self.s_motd.get(), "server-port": self.s_port.get(), "max-players": self.s_max.get(),
                                "gamemode": self.s_mode.get(), "difficulty": self.s_diff.get(),
                                "online-mode": "false" if self.s_pirate.get() else "true"})
        messagebox.showinfo("Vrok", "Saved. Restart the server to apply.")
        self.update_state()

    def update_server(self):
        if self.running:
            return messagebox.showinfo("Vrok", "Stop the server before updating.")
        if not self.base:
            return

        def go():
            try:
                self.ui(self.say, "Checking for updates...", 0)
                ver, build, url = paper_latest()
                download(url, os.path.join(self.base, "server.jar"), lambda p: self.ui(self.prog.set, p))
                self.cfg["mc_version"] = ver
                save_cfg(self.cfg)
                self.ui(self.say, f"Updated to Minecraft {ver} (build {build}). Back up your world if you moved versions!", 1)
            except Exception as e:
                self.ui(self.say, f"Update failed: {e}")
        threading.Thread(target=go, daemon=True).start()

    def change_folder(self):
        if self.running:
            return messagebox.showinfo("Vrok", "Stop the server first.")
        folder = filedialog.askdirectory(title="Choose a folder for your server")
        if folder:
            self.cfg["folder"] = os.path.join(folder, "VrokServer")
            save_cfg(self.cfg)
            self.refresh_all()

    def on_close(self):
        if self.running:
            self.send("stop")
            try:
                self.proc.wait(timeout=20)
            except Exception:
                self.proc.kill()
        self.destroy()


if __name__ == "__main__":
    Vrok().mainloop()
