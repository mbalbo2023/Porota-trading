(
set -Eeuo pipefail
if [ "$(id -u)" -eq 0 ]; then root=(/usr/bin/python3 -I -); else root=(sudo -n /usr/bin/python3 -I -); fi
if ! result="$("${root[@]}" <<'PY_B4'
import collections, hashlib, json, os, pathlib, pwd, subprocess, time
out={"schema":"rc6.b4.route-scope.v2","b4":"HOLD","b5":"NOT_EXECUTED","b6":"NO_VERIFICADO","mutation_authorized":False}
if os.geteuid()!=0:
    out["error"]="ROOT_REQUIRED"; print(json.dumps(out)); raise SystemExit(1)
p=pwd.getpwuid(1000)
home=pathlib.Path(p.pw_dir)
state=home/".local/state/porota-rc6"
out["boot_sha256"]=hashlib.sha256(pathlib.Path("/proc/sys/kernel/random/boot_id").read_bytes()).hexdigest()
out["filesystems"]={}
for k,path in {"root":pathlib.Path("/"),"home":home,"state_parent":state.parent,"state":state,"trading_data":pathlib.Path("/opt/porota-trading/data"),"docker_store":home/".local/share/porota-rc6/docker"}.items():
    try:
        if any(x.is_symlink() for x in (path,*path.parents)): raise ValueError("ALIAS")
        st=path.stat()
        m=json.loads(subprocess.check_output(["/usr/bin/findmnt","-J","-T",str(path),"-o","TARGET,MAJ:MIN,FSROOT,FSTYPE"],timeout=2))["filesystems"][0]
        out["filesystems"][k]={"dev":f"{os.major(st.st_dev)}:{os.minor(st.st_dev)}","mount_dev":m["maj:min"],"fs":m["fstype"],"exact_mount":m["target"]==str(path),"fsroot_is_root":m["fsroot"]=="/"}
    except (OSError,ValueError,KeyError,IndexError,subprocess.SubprocessError) as e:
        out["filesystems"][k]={"unknown":type(e).__name__}
counts=collections.Counter(); deadline=time.monotonic()+5; scanned=0; incomplete=False
try: gid=state.parent.lstat().st_gid if not any(x.is_symlink() for x in (state.parent,*state.parent.parents)) else None
except OSError: gid=None
for name in os.listdir("/proc"):
    if not name.isdecimal(): continue
    if scanned>=512 or time.monotonic()>deadline: incomplete=True; break
    scanned+=1
    try:
        proc=pathlib.Path("/proc")/name
        fields=dict(line.split(":",1) for line in (proc/"status").read_text().splitlines() if ":" in line)
        uids=list(map(int,fields["Uid"].split())); gids=list(map(int,fields["Gid"].split()+fields.get("Groups","").split()))
        if uids[3]==0 or not (1000 in uids or (gid is not None and gid in gids)): continue
        v=(proc/"attr/current").read_text().strip("\x00\n ")
        counts["unconfined" if v=="unconfined" else "enforce" if v.endswith("(enforce)") else "complain" if v.endswith("(complain)") else "unknown"]+=1
    except (OSError,ValueError,KeyError,IndexError): counts["unreadable_or_exited"]+=1
out.update({"processes_scanned":scanned,"capped":incomplete,"potential_nonroot_writers_apparmor":dict(counts),"scope":"POINT_IN_TIME_ONLY_NO_FD_MAP_OR_EXIT_PROOF"})
print(json.dumps(out,sort_keys=True,separators=(",",":")))
PY_B4
)"; then
  if [ -z "$result" ]; then result='{"schema":"rc6.b4.route-scope.v2","b4":"HOLD","error":"ROOT_COMMAND_FAILED","mutation_authorized":false}'; fi
fi
printf '%s\n' "$result"
if command -v termux-clipboard-set >/dev/null 2>&1 && printf '%s' "$result" | timeout 2 termux-clipboard-set; then
  printf '%s\n' 'Portapapeles: copiado mediante Termux.' >&2
elif [ -n "${WAYLAND_DISPLAY:-}" ] && command -v wl-copy >/dev/null 2>&1 && printf '%s' "$result" | timeout 2 wl-copy; then
  printf '%s\n' 'Portapapeles: copiado mediante Wayland.' >&2
elif [ -n "${DISPLAY:-}" ] && command -v xclip >/dev/null 2>&1 && printf '%s' "$result" | timeout 2 xclip -selection clipboard; then
  printf '%s\n' 'Portapapeles: copiado mediante X11.' >&2
elif [ -t 1 ]; then
  printf '\033]52;c;%s\a' "$(printf '%s' "$result" | base64 -w0)"
  printf '%s\n' 'Portapapeles: enviado al cliente por OSC52; depende de que la terminal lo admita.' >&2
else
  printf '%s\n' 'Portapapeles no disponible: el JSON queda impreso arriba.' >&2
fi
)
