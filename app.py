import os
import sys
import json
import shlex
import urllib.request
import urllib.error
import urllib.parse
import uuid
import time
import re
import socket
import threading
import subprocess
import hmac
import hashlib
from datetime import datetime

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, 'data')
CONFIG_FILE = os.path.join(DATA_DIR, 'config.json')

try:
    os.umask(0o077)
except Exception:
    pass


def _chmod_600(path):
    try:
        if os.name != 'nt' and os.path.exists(path):
            os.chmod(path, 0o600)
    except Exception:
        pass


def _write_json_600(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp_p = path + '.tmp'
    fd = os.open(tmp_p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as f:
        json.dump(obj, f, indent=2, ensure_ascii=False)
    _chmod_600(tmp_p)
    os.replace(tmp_p, path)
    _chmod_600(path)


if len(sys.argv) > 1 and sys.argv[1] in ('passwd', 'password'):
    print("==========================================================")
    print("  VPS Cluster Manager - 管理员密码与入口路径维护")
    print("==========================================================")
    cfg_path = CONFIG_FILE if os.path.exists(CONFIG_FILE) else "/etc/vps-cluster-manager/config.json"
    cfg = {}
    if os.path.exists(cfg_path):
        try:
            with open(cfg_path, 'r', encoding='utf-8') as f:
                cfg = json.load(f)
        except Exception:
            cfg = {}
    g = cfg.setdefault("global", {})
    cur_pwd = g.get("admin_password") or "[尚未设定 / 首次初始化模式]"
    cur_path = g.get("login_path") or "login"
    cur_stealth = "已开启 (防扫描隐蔽模式，未授权访问根路径返回404)" if g.get("stealth_mode") else "未开启 (常规模式)"
    print(f"当前私密管理入口: /{cur_path}")
    print(f"防扫描隐蔽状态:   {cur_stealth}")
    print(f"当前管理员密码:   {cur_pwd}")
    print("----------------------------------------------------------")
    try:
        changed = False
        new_p = input("请输入新的管理员密码 (直接回车保持不变): ").strip()
        if new_p:
            if len(new_p) < 5:
                print("错误: 为保障安全，密码长度不能少于 5 位！")
                sys.exit(1)
            g["admin_password"] = new_p
            changed = True
            print(f"[ OK ] 管理员密码已成功重设为: {new_p}")

        new_path = input("请输入新的自定义管理入口路径 (如: my_secret_admin，直接回车保持不变): ").strip().lstrip('/')
        if new_path:
            clean_path = re.sub(r'[^a-zA-Z0-9_\-]', '', new_path)
            if clean_path:
                g["login_path"] = clean_path
                changed = True
                print(f"[ OK ] 管理入口路径已成功设置为: /{clean_path}")

        if changed:
            for sync_p in {cfg_path, CONFIG_FILE, "/etc/vps-cluster-manager/config.json", "/var/backups/vps-cluster-manager-config.json"}:
                if sync_p == cfg_path or os.path.exists(os.path.dirname(sync_p)):
                    try:
                        _write_json_600(sync_p, cfg)
                    except Exception:
                        pass
    except (KeyboardInterrupt, EOFError):
        print("\n操作已取消")
    sys.exit(0)

from flask import Flask, request, jsonify, render_template, send_file, Response, make_response, redirect

app = Flask(__name__, static_folder='static', template_folder='templates')
os.makedirs(DATA_DIR, exist_ok=True)

# Try importing paramiko; if unavailable, fallback runner will be used
try:
    import paramiko
    PARAMIKO_AVAILABLE = True
except ImportError:
    PARAMIKO_AVAILABLE = False

try:
    import requests
    REQUESTS_AVAILABLE = True
except ImportError:
    REQUESTS_AVAILABLE = False

config_lock = threading.RLock()
tasks = {}
tasks_lock = threading.RLock()

# Dedicated permanent system backup directory (completely outside git repository)
ETC_BACKUP_DIR = "/etc/vps-cluster-manager"
ETC_ROLL_DIR = "/etc/vps-cluster-manager/backups"

DEFAULT_CONFIG = {
    "global": {
        "admin_password": "",
        "login_path": "login",
        "stealth_mode": False,
        "push_url": "",
        "push_token": "",
        "auto_push": True,
        "cluster_public_url": "",
        "cf_dns_token": "",
        "default_protocols": {
            "reality": True,
            "hy2": True,
            "tuic": True,
            "anytls": False,
            "snell": False
        },
        "default_snell_mode": "default",
        "default_warp_mode": "off",
        "default_argo_protocol": "http2",
        "default_argo_transport": "xhttp",
        "default_argo_xhttp_mode": "stream-up",
        "default_argo_xhttp_alpn": "h3",
        "default_hop_range": "30000-32000",
        "default_ssh_port": 22,
        "default_ssh_user": "root",
        "install_script_url": "https://raw.githubusercontent.com/kzhx666/sb-install-plus/main/install.sh",
        "install_script_token": "",
        "concurrency": 5,
        "auto_inspect": False,
        "auto_inspect_interval": 60,
        "cn_probe_enabled": False,
        "cn_probe_host": "",
        "cn_probe_port": 22,
        "cn_probe_user": "root",
        "cn_probe_password": "",
        "cn_probe_private_key": ""
    },
    "servers": []
}

def find_all_backup_configs():
    """Scans all possible disk locations and returns list of candidate file paths."""
    candidates = []
    
    # 1. Known primary and historical paths (including dedicated /etc/ paths; never scan world-writable /tmp)
    static_paths = [
        os.path.join(ETC_BACKUP_DIR, "config.json"),
        os.path.join(ETC_BACKUP_DIR, "config.json.bak"),
        os.path.join(DATA_DIR, "config.json.bak"),
        os.path.join(DATA_DIR, "config.json.tmp"),
        "/var/backups/vps-cluster-manager-config.json",
        "/root/vps-cluster-manager/data/config.json",
        "/root/vps-cluster-manager/data/config.json.bak",
        "/root/vps-cluster-manager/data/config.json.tmp",
        "/root/vps-cluster-manager/config.json",
        "/opt/vps-cluster-manager/data/config.json.bak",
        "/opt/vps-cluster-manager/data/config.json.tmp"
    ]
    for p in static_paths:
        if os.path.isfile(p):
            candidates.append(p)

    # 2. Check dedicated permanent /etc/vps-cluster-manager/backups/
    if os.path.isdir(ETC_ROLL_DIR):
        try:
            for f in os.listdir(ETC_ROLL_DIR):
                if f.endswith('.json'):
                    fp = os.path.join(ETC_ROLL_DIR, f)
                    if os.path.isfile(fp) and fp not in candidates:
                        candidates.append(fp)
        except Exception:
            pass

    # 3. Check /opt/vps-cluster-manager/data/backups/
    roll_dir = os.path.join(DATA_DIR, 'backups')
    if os.path.isdir(roll_dir):
        try:
            for f in os.listdir(roll_dir):
                if f.endswith('.json'):
                    fp = os.path.join(roll_dir, f)
                    if os.path.isfile(fp) and fp not in candidates:
                        candidates.append(fp)
        except Exception:
            pass

    # 4. Check /var/backups/
    if os.path.isdir('/var/backups'):
        try:
            for f in os.listdir('/var/backups'):
                if ('vps' in f.lower() or 'cluster' in f.lower()) and f.endswith('.json'):
                    fp = os.path.join('/var/backups', f)
                    if os.path.isfile(fp) and fp not in candidates:
                        candidates.append(fp)
        except Exception:
            pass

    return candidates

def load_config():
    with config_lock:
        data = None
        if os.path.exists(CONFIG_FILE):
            try:
                with open(CONFIG_FILE, 'r', encoding='utf-8') as f:
                    data = json.load(f)
            except Exception as e:
                print(f"[ERROR] Failed to load config from {CONFIG_FILE}: {e}")

        # If data is missing or has empty servers list, exhaustively search all historical paths and backups
        if not data or not data.get("servers"):
            best_servers = []
            best_global = {}
            for cand in find_all_backup_configs():
                if cand != CONFIG_FILE:
                    try:
                        with open(cand, 'r', encoding='utf-8') as f:
                            cand_data = json.load(f)
                            if isinstance(cand_data, dict):
                                srvs = cand_data.get("servers", [])
                                if len(srvs) > len(best_servers):
                                    best_servers = srvs
                                    if cand_data.get("global"):
                                        best_global = cand_data.get("global")
                                    print(f"[INFO] Auto-discovered {len(srvs)} servers from historical backup {cand}")
                    except Exception:
                        pass

            if best_servers:
                if not data:
                    data = json.loads(json.dumps(DEFAULT_CONFIG))
                data["servers"] = best_servers
                if best_global:
                    data.setdefault("global", {}).update(best_global)
                print(f"[INFO] Successfully auto-recovered {len(best_servers)} VPS nodes into active config!")
                save_config_unlocked(data)

        if not data:
            data = json.loads(json.dumps(DEFAULT_CONFIG))
            save_config_unlocked(data)
            return data

        # merge with defaults if keys missing
        for k, v in DEFAULT_CONFIG["global"].items():
            if k not in data.get("global", {}):
                data.setdefault("global", {})[k] = v

        # Auto-migrate legacy protocols (only keep reality, hy2, tuic) and argo_transport (ws)
        modified_tags = False
        g_protos = data.setdefault("global", {}).get("default_protocols")
        if not isinstance(g_protos, dict):
            data["global"]["default_protocols"] = {"reality": True, "hy2": True, "tuic": True, "anytls": False, "snell": False}
            modified_tags = True
        else:
            if "xhttp" in g_protos or "awg" in g_protos:
                g_protos.pop("xhttp", None)
                g_protos.pop("awg", None)
                modified_tags = True
            for pk in ("reality", "hy2", "tuic"):
                if pk not in g_protos:
                    g_protos[pk] = True
                    modified_tags = True
            for pk in ("anytls", "snell"):
                if pk not in g_protos:
                    g_protos[pk] = False
                    modified_tags = True

        for s in data.get("servers", []):
            cur_at = (s.get("argo_transport") or "").strip().lower()
            if cur_at and cur_at not in ("xhttp", "both", "ws"):
                s["argo_transport"] = "xhttp"
                modified_tags = True
            cur_xm = (s.get("argo_xhttp_mode") or "").strip().lower()
            if cur_xm and cur_xm not in ("stream-up", "auto", "packet-up", "stream-one"):
                s["argo_xhttp_mode"] = "stream-up"
                modified_tags = True
            base_name = (s.get("name") or s.get("host") or "").strip()
            if not base_name:
                continue

            tag_m = (s.get("tag_main") or "").strip()
            if not tag_m or tag_m == base_name or tag_m == s.get("host", "").strip():
                s["tag_main"] = f"{base_name}本机"
                modified_tags = True

            tag_a = (s.get("tag_argo") or "").strip()
            if not tag_a or tag_a.endswith("-Argo") or tag_a == base_name or tag_a == s.get("host", "").strip():
                s["tag_argo"] = f"{base_name}优选"
                modified_tags = True

        if modified_tags:
            save_config_unlocked(data)

        return data

def save_config_unlocked(data):
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        _write_json_600(CONFIG_FILE, data)

        # Multi-layer rolling backups (Never wipe non-empty backups with empty ones)
        curr_servers = data.get("servers", [])
        if curr_servers:
            # 1. Update directory backup
            try:
                bak_file = os.path.join(DATA_DIR, 'config.json.bak')
                _write_json_600(bak_file, data)
            except Exception:
                pass

            # 2. Update system-wide backup in /var/backups
            try:
                os.makedirs('/var/backups', exist_ok=True)
                sys_bak = '/var/backups/vps-cluster-manager-config.json'
                _write_json_600(sys_bak, data)
            except Exception:
                pass

            # 3. Create persistent rolling backup with timestamp in data/backups
            try:
                roll_dir = os.path.join(DATA_DIR, 'backups')
                os.makedirs(roll_dir, exist_ok=True)
                ts = datetime.now().strftime("%Y%m%d_%H%M%S")
                _write_json_600(os.path.join(roll_dir, f"config_{ts}.json"), data)
                # Keep up to 30 rolling backups
                all_baks = sorted([os.path.join(roll_dir, f) for f in os.listdir(roll_dir) if f.endswith('.json')])
                while len(all_baks) > 30:
                    oldest = all_baks.pop(0)
                    try:
                        os.remove(oldest)
                    except Exception:
                        pass
            except Exception:
                pass

            # 4. Update dedicated system backup in /etc/vps-cluster-manager (never affected by git updates)
            try:
                os.makedirs(ETC_ROLL_DIR, exist_ok=True)
                etc_cfg = os.path.join(ETC_BACKUP_DIR, "config.json")
                _write_json_600(etc_cfg, data)
                etc_roll_file = os.path.join(ETC_ROLL_DIR, f"config_{ts}.json")
                _write_json_600(etc_roll_file, data)
                # Keep up to 30 rolling backups in /etc/vps-cluster-manager/backups
                etc_baks = sorted([os.path.join(ETC_ROLL_DIR, f) for f in os.listdir(ETC_ROLL_DIR) if f.endswith('.json')])
                while len(etc_baks) > 30:
                    oldest = etc_baks.pop(0)
                    try:
                        os.remove(oldest)
                    except Exception:
                        pass
            except Exception:
                pass
    except Exception as e:
        print(f"[ERROR] Failed to save config: {e}")

def save_config(data):
    with config_lock:
        save_config_unlocked(data)


def _harden_permissions():
    """目录收紧到 0700，历史备份文件修正为 0600。"""
    for d in (DATA_DIR, ETC_BACKUP_DIR, ETC_ROLL_DIR):
        try:
            os.makedirs(d, mode=0o700, exist_ok=True)
            if os.name != 'nt':
                os.chmod(d, 0o700)
        except Exception:
            pass
    try:
        for p in find_all_backup_configs():
            _chmod_600(p)
    except Exception:
        pass


_harden_permissions()

# ------------------------------------------------------------------------------
# SSH Runner Helper
# ------------------------------------------------------------------------------
class SSHRunner:
    def __init__(self, host, port=22, user='root', password=None, private_key=None, timeout=12):
        self.host = host
        self.port = int(port or 22)
        self.user = user or 'root'
        self.password = password or ''
        self.private_key = private_key or ''
        self.timeout = timeout
        self.client = None

    def connect(self):
        if PARAMIKO_AVAILABLE:
            client = paramiko.SSHClient()
            client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
            kwargs = {
                'hostname': self.host,
                'port': self.port,
                'username': self.user,
                'timeout': self.timeout,
                'banner_timeout': self.timeout,
                'auth_timeout': self.timeout
            }
            if self.private_key and self.private_key.strip():
                import io
                key_file = io.StringIO(self.private_key.strip())
                pkey = None
                for key_cls in (paramiko.RSAKey, paramiko.Ed25519Key, paramiko.ECDSAKey):
                    key_file.seek(0)
                    try:
                        pkey = key_cls.from_private_key(key_file)
                        break
                    except Exception:
                        continue
                if pkey:
                    kwargs['pkey'] = pkey
                else:
                    raise Exception("无法解析提供的私钥，请确认私钥格式(RSA/Ed25519/ECDSA)")
            elif self.password:
                kwargs['password'] = self.password
                kwargs['look_for_keys'] = False
                kwargs['allow_agent'] = False
            else:
                kwargs['look_for_keys'] = True
                kwargs['allow_agent'] = True

            client.connect(**kwargs)
            self.client = client
            return True
        else:
            # Test TCP connection first (IPv4/IPv6 dual-stack compatible)
            clean_h = (self.host or '').strip().strip('[]')
            try:
                sock = socket.create_connection((clean_h, self.port), timeout=self.timeout)
                sock.close()
            except Exception:
                raise Exception(f"无法连接目标服务器端口 {self.host}:{self.port}")
            return True

    def run_cmd(self, cmd, log_callback=None, timeout=300, pty=True):
        if PARAMIKO_AVAILABLE and self.client:
            transport = self.client.get_transport()
            channel = transport.open_session()
            channel.set_combine_stderr(True)
            if pty:
                channel.get_pty()
            channel.settimeout(timeout)
            channel.exec_command(cmd)

            output_lines = []
            buf = ""
            start_time = time.time()

            while True:
                if channel.recv_ready():
                    data = channel.recv(4096).decode('utf-8', errors='replace')
                    if not data:
                        break
                    buf += data
                    while '\n' in buf:
                        line, buf = buf.split('\n', 1)
                        clean_line = line.replace('\r', '')
                        output_lines.append(clean_line)
                        if log_callback:
                            log_callback(clean_line)
                elif channel.exit_status_ready():
                    if buf:
                        clean_line = buf.replace('\r', '')
                        output_lines.append(clean_line)
                        if log_callback:
                            log_callback(clean_line)
                    break
                else:
                    time.sleep(0.05)
                if time.time() - start_time > timeout:
                    channel.close()
                    raise TimeoutError(f"命令执行超时 ({timeout}s)")

            exit_code = channel.recv_exit_status()
            channel.close()
            return exit_code, "\n".join(output_lines)
        else:
            # Fallback to local ssh subprocess
            ssh_cmd = [
                'ssh',
                '-o', 'StrictHostKeyChecking=no',
                '-o', f'ConnectTimeout={self.timeout}',
                '-p', str(self.port),
                f'{self.user}@{self.host}',
                cmd
            ]
            proc = subprocess.Popen(ssh_cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors='replace')
            output_lines = []
            for line in proc.stdout:
                clean_line = line.rstrip('\r\n')
                output_lines.append(clean_line)
                if log_callback:
                    log_callback(clean_line)
            proc.wait()
            return proc.returncode, "\n".join(output_lines)

    def upload_text(self, remote_path, content_str, mode=0o700, timeout=60):
        """将脚本文本通过 SFTP（不可用时自动降级为 SSH stdin 流）安全直推至远端 VPS，凭据永不离开面板机。"""
        data_bytes = content_str.replace('\r\n', '\n').replace('\r', '\n').encode('utf-8')
        if PARAMIKO_AVAILABLE and self.client:
            # 1. 优先走 Paramiko SFTP（最快且无 Shell 长度/转义问题）
            sftp = None
            try:
                sftp = self.client.open_sftp()
                with sftp.open(remote_path, 'wb') as rf:
                    rf.write(data_bytes)
                try:
                    sftp.chmod(remote_path, mode)
                except Exception:
                    pass
                return "sftp"
            except Exception:
                pass
            finally:
                if sftp:
                    try:
                        sftp.close()
                    except Exception:
                        pass

            # 2. 兼容未装 openssh-sftp-server 的极简 Alpine/NAT 主机：通过 SSH exec stdin 流式传输 gzip+base64
            import base64 as _b64, gzip as _gzip
            gz_b64 = _b64.b64encode(_gzip.compress(data_bytes, compresslevel=6))
            raw_b64 = _b64.b64encode(data_bytes)
            q_path = shlex.quote(remote_path)
            oct_mode = format(mode, 'o')
            # 先尝试 gzip+base64（体积小 4 倍），若远端缺 gzip 则退回纯 base64
            for payload_b, cmd_tpl, via in (
                (gz_b64, f"command -v gzip >/dev/null 2>&1 && base64 -d | gzip -dc > {q_path} && chmod {oct_mode} {q_path}", "ssh-stream-gz"),
                (raw_b64, f"base64 -d > {q_path} && chmod {oct_mode} {q_path}", "ssh-stream-b64"),
            ):
                transport = self.client.get_transport()
                ch = transport.open_session()
                ch.set_combine_stderr(True)
                ch.settimeout(timeout)
                ch.exec_command(cmd_tpl)
                view = memoryview(payload_b)
                pos = 0
                step = 16384
                while pos < len(view):
                    ch.sendall(view[pos:pos + step])
                    pos += step
                ch.shutdown_write()
                # 读尽输出等待退出码
                st = time.time()
                out_chunks = []
                while True:
                    if ch.recv_ready():
                        chunk = ch.recv(4096)
                        if not chunk:
                            break
                        out_chunks.append(chunk)
                    elif ch.exit_status_ready():
                        break
                    else:
                        time.sleep(0.03)
                    if time.time() - st > timeout:
                        ch.close()
                        raise TimeoutError(f"上传文件超时 ({timeout}s)")
                rc = ch.recv_exit_status()
                ch.close()
                if rc == 0:
                    return via
            raise RuntimeError("SFTP 与 SSH 流式上传均失败，请确认目标机 /tmp 可写且具备 base64 命令")
        else:
            q_path = shlex.quote(remote_path)
            oct_mode = format(mode, 'o')
            ssh_cmd = [
                'ssh', '-o', 'StrictHostKeyChecking=no', '-o', f'ConnectTimeout={self.timeout}',
                '-p', str(self.port), f'{self.user}@{self.host}',
                f"cat > {q_path} && chmod {oct_mode} {q_path}"
            ]
            proc = subprocess.run(ssh_cmd, input=data_bytes, capture_output=True, timeout=timeout)
            if proc.returncode != 0:
                raise RuntimeError(f"ssh 上传失败 (exit {proc.returncode}): {proc.stderr.decode('utf-8', 'replace')[:160]}")
            return "ssh-cli"

    def close(self):
        if self.client:
            try:
                self.client.close()
            except Exception:
                pass
            self.client = None

# ------------------------------------------------------------------------------
# Task Tracker Helper
# ------------------------------------------------------------------------------
def create_task(task_type, server_id, server_name=""):
    task_id = str(uuid.uuid4())
    task = {
        "id": task_id,
        "type": task_type,
        "server_id": server_id,
        "server_name": server_name,
        "status": "running",
        "progress": 5,
        "step": "准备执行任务...",
        "logs": [],
        "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "finished_at": None,
        "error": None
    }
    with tasks_lock:
        if len(tasks) > 500:
            finished = [k for k, v in tasks.items() if v.get("status") in ("success", "error")]
            if len(finished) > 100:
                sorted_old = sorted(finished, key=lambda k: tasks[k].get("created_at", ""))
                for old_k in sorted_old[:50]:
                    tasks.pop(old_k, None)
        tasks[task_id] = task
    return task_id

ANSI_ESCAPE = re.compile(r'(\x1b\[[0-9;?]*[a-zA-Z]|\ufffd\[[0-9]+(;[0-9]+)*[a-zA-Z]|\[[0-9]{1,2}(;[0-9]{1,2})*m)')

def strip_ansi(text):
    if not text:
        return ""
    clean = ANSI_ESCAPE.sub('', str(text))
    return clean.replace('\ufffd', '')

def append_task_log(task_id, message, step=None, progress=None):
    with tasks_lock:
        if task_id in tasks:
            ts = datetime.now().strftime("%H:%M:%S")
            clean_msg = strip_ansi(str(message))
            tasks[task_id]["logs"].append(f"[{ts}] {clean_msg}")
            if step is not None:
                tasks[task_id]["step"] = step
            if progress is not None:
                tasks[task_id]["progress"] = progress

def finish_task(task_id, success=True, error=None):
    with tasks_lock:
        if task_id in tasks:
            tasks[task_id]["status"] = "success" if success else "error"
            tasks[task_id]["progress"] = 100 if success else tasks[task_id]["progress"]
            tasks[task_id]["finished_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            if error:
                tasks[task_id]["error"] = str(error)
                ts = datetime.now().strftime("%H:%M:%S")
                tasks[task_id]["logs"].append(f"[{ts}] [ERR] {error}")

# ------------------------------------------------------------------------------
# Helpers: Token Cleaning
# ------------------------------------------------------------------------------
def clean_argo_token(val):
    """Clean Argo Tunnel token by stripping command prefixes and trailing options."""
    if not val:
        return ""
    val = str(val).strip()
    idx = val.find("eyJ")
    if idx != -1:
        val = val[idx:]
        val = val.split()[0].strip("'\"`;")
    return val.strip()

# ------------------------------------------------------------------------------
# NAT Port Allocation Calculator
# ------------------------------------------------------------------------------
def calculate_ports(server, global_cfg):
    port_mode = server.get('port_mode', 'auto')
    port_range = server.get('port_range', '').strip()
    protocols = global_cfg.get('default_protocols', {})
    enable_r = 1 if protocols.get('reality', True) else 0
    enable_h = 1 if protocols.get('hy2', True) else 0
    enable_t = 1 if protocols.get('tuic', True) else 0
    enable_a = 1 if protocols.get('anytls', False) else 0
    enable_s = 1 if protocols.get('snell', False) else 0

    if port_mode == 'nat' and port_range:
        # Expected format: "10020-10039" or "10020,10021,10022..."
        if '-' in port_range:
            parts = port_range.split('-')
            start_p = int(parts[0].strip())
            end_p = int(parts[1].strip())
            port_list = list(range(start_p, end_p + 1))
        elif ',' in port_range:
            port_list = [int(p.strip()) for p in port_range.split(',') if p.strip().isdigit()]
        else:
            port_list = [int(port_range.strip())]

        needed_ports = enable_r + enable_h + enable_t + enable_a + enable_s
        if len(port_list) < needed_ports:
            raise ValueError(f"NAT 端口池数量不足！已启用 {needed_ports} 个协议，但仅提供了 {len(port_list)} 个端口。")

        idx = 0
        p_reality = port_list[idx] if enable_r else 0
        if enable_r: idx += 1
        p_hy2 = port_list[idx] if enable_h else 0
        if enable_h: idx += 1
        p_tuic = port_list[idx] if enable_t else 0
        if enable_t: idx += 1
        p_anytls = port_list[idx] if enable_a else 0
        if enable_a: idx += 1
        p_snell = port_list[idx] if enable_s else 0
        if enable_s: idx += 1

        remaining_ports = port_list[idx:]
        hop_range = ""
        if len(remaining_ports) >= 2 and enable_h:
            if remaining_ports == list(range(remaining_ports[0], remaining_ports[-1] + 1)):
                hop_range = f"{remaining_ports[0]}-{remaining_ports[-1]}"
            else:
                hop_range = ",".join(str(p) for p in remaining_ports)

        parts_sum = []
        if enable_r: parts_sum.append(f"Reality:{p_reality}")
        if enable_h: parts_sum.append(f"Hy2:{p_hy2}")
        if enable_t: parts_sum.append(f"TUIC:{p_tuic}")
        if enable_a: parts_sum.append(f"AnyTLS:{p_anytls}")
        if enable_s: parts_sum.append(f"Snell:{p_snell}")
        parts_sum.append(f"跳跃:{hop_range or '无'}")

        return {
            "mode": "nat",
            "p_reality": p_reality,
            "p_hy2": p_hy2,
            "p_tuic": p_tuic,
            "p_anytls": p_anytls,
            "p_snell": p_snell,
            "hop_range": hop_range,
            "allocated_summary": " ".join(parts_sum)
        }
    else:
        # Standard auto mode: find free ports or leave empty for installer auto-detect
        default_hop = (global_cfg.get("default_hop_range") or "30000-32000").strip() if enable_h else ""
        return {
            "mode": "auto",
            "p_reality": 0,
            "p_hy2": 0,
            "p_tuic": 0,
            "p_anytls": 0,
            "p_snell": 0,
            "hop_range": default_hop,
            "allocated_summary": f"标准全端口 (随机安全高位端口 + 跳跃:{default_hop or '无'})"
        }

# ------------------------------------------------------------------------------
# Distro Bootstrap & Time Calibration Shell Script
# ------------------------------------------------------------------------------
BOOTSTRAP_SCRIPT = r'''#!/bin/sh
set -e
info() { echo "[BOOTSTRAP] $*"; }

OS_NAME="unknown"
OS_VER="unknown"
if [ -f /etc/os-release ]; then
  . /etc/os-release
  OS_NAME="${ID:-unknown}"
  OS_VER="${VERSION_ID:-unknown}"
fi
ARCH="$(uname -m)"

info "Detected OS: $OS_NAME $OS_VER ($ARCH)"

# ==============================================================================
# 1. 纯 IPv6 VPS 检测与公共 NAT64 / DNS64 自动打通
# ==============================================================================
if ! curl -s4m2 https://1.1.1.1 >/dev/null 2>&1 && ! ping -c 1 -W 2 1.1.1.1 >/dev/null 2>&1; then
  if curl -s6m2 https://[2606:4700:4700::1111] >/dev/null 2>&1 || ping6 -c 1 -W 2 2606:4700:4700::1111 >/dev/null 2>&1; then
    info "检测到服务器为纯 IPv6 VPS (无直接 IPv4 外网出站路由)！"
    info "正在自动配置公共 NAT64 / DNS64 翻译解析，打通全球 IPv4 与 GitHub 访问通道..."
    if ! grep -q "2a01:4f9:c010:3f02::1" /etc/resolv.conf 2>/dev/null; then
      cp /etc/resolv.conf /etc/resolv.conf.bak 2>/dev/null || true
      cat > /tmp/resolv.conf <<'EOF_DNS'
nameserver 2a01:4f9:c010:3f02::1
nameserver 2a00:1098:2b::1
nameserver 2a00:1098:2c::1
EOF_DNS
      cat /etc/resolv.conf >> /tmp/resolv.conf 2>/dev/null || true
      cp /tmp/resolv.conf /etc/resolv.conf 2>/dev/null || true
      rm -f /tmp/resolv.conf
      info "NAT64 / DNS64 注入完成，纯 IPv6 主机已获得 IPv4 通信能力！"
    fi
  fi
fi

# ==============================================================================
# 2. 根分区磁盘安全检查与智能动态虚拟内存 (Swap) 挂载 (杜绝爆磁盘/爆内存)
# ==============================================================================
# 2.1 紧急磁盘自救: 若磁盘可用空间告急 (<300MB) 且已存在过大的 /swapfile，立刻释放以恢复磁盘可用空间
DISK_FREE_MB=$(df -m / 2>/dev/null | awk 'END {print $(NF-2)}')
if [ "${DISK_FREE_MB:-0}" -lt 300 ] && [ -f /swapfile ]; then
  info "检测到根分区可用空间告急 (${DISK_FREE_MB:-0}MB < 300MB) 且存在旧 Swapfile，正在释放以恢复磁盘配额..."
  swapoff /swapfile 2>/dev/null || true
  rm -f /swapfile 2>/dev/null || true
  sed -i '/\/swapfile/d' /etc/fstab 2>/dev/null || true
  DISK_FREE_MB=$(df -m / 2>/dev/null | awk 'END {print $(NF-2)}')
  info "旧 Swapfile 已成功释放！当前磁盘已恢复可用空间: ${DISK_FREE_MB:-0}MB"
fi

# 2.2 智能根据物理内存和磁盘剩余动态规划 Swap 大小
MEM_TOTAL=$(awk '/MemTotal/ {print $2}' /proc/meminfo 2>/dev/null || echo 0)
SWAP_TOTAL=$(awk '/SwapTotal/ {print $2}' /proc/meminfo 2>/dev/null || echo 0)

# 仅在物理内存不足 1GB 且当前无有效 Swap 的机器上按需轻量分配
if [ "$MEM_TOTAL" -lt 1048576 ] && [ "$SWAP_TOTAL" -lt 262144 ]; then
  SWAP_SIZE_MB=0
  if [ "${DISK_FREE_MB:-0}" -ge 2500 ]; then
    SWAP_SIZE_MB=1024
  elif [ "${DISK_FREE_MB:-0}" -ge 1200 ]; then
    SWAP_SIZE_MB=512
  elif [ "${DISK_FREE_MB:-0}" -ge 600 ]; then
    SWAP_SIZE_MB=256
  fi

  if [ "$SWAP_SIZE_MB" -gt 0 ] && [ ! -f /swapfile ]; then
    info "检测到服务器物理内存 $((MEM_TOTAL/1024))MB，磁盘可用 ${DISK_FREE_MB}MB，智能安全分配 ${SWAP_SIZE_MB}MB Swapfile..."
    fallocate -l ${SWAP_SIZE_MB}M /swapfile 2>/dev/null || dd if=/dev/zero of=/swapfile bs=1M count=${SWAP_SIZE_MB} 2>/dev/null || true
    if [ -f /swapfile ]; then
      chmod 600 /swapfile
      mkswap /swapfile >/dev/null 2>&1 || true
      if swapon /swapfile 2>/dev/null; then
        if ! grep -q "/swapfile" /etc/fstab 2>/dev/null; then
          echo "/swapfile swap swap defaults 0 0" >> /etc/fstab 2>/dev/null || true
        fi
        info "${SWAP_SIZE_MB}MB 虚拟内存 (Swapfile) 已成功激活挂载！"
      else
        # 部分 OpenVZ / LXC 容器内核禁止 swapon，立即清理掉文件，不白占磁盘
        rm -f /swapfile 2>/dev/null || true
        info "受限虚拟化环境禁止 swapon，已自动回收释放 ${SWAP_SIZE_MB}MB 磁盘空间！"
      fi
    fi
  else
    info "当前磁盘可用空间紧凑 (${DISK_FREE_MB:-0}MB)，跳过分配 Swapfile，优先确保系统运行及核心下载所需磁盘空间安全！"
  fi
fi

# ==============================================================================
# 3. 清理云厂商 (如甲骨文 Oracle、AWS) 默认入站阻断链并放行
# ==============================================================================
info "正在优化防火墙入站规则，清理 Oracle/AWS 默认 REJECT 阻断策略..."
if command -v iptables >/dev/null 2>&1; then
  iptables -D INPUT -j REJECT 2>/dev/null || true
  iptables -D FORWARD -j REJECT 2>/dev/null || true
  iptables -P INPUT ACCEPT 2>/dev/null || true
  iptables -P FORWARD ACCEPT 2>/dev/null || true
fi
if command -v ip6tables >/dev/null 2>&1; then
  ip6tables -D INPUT -j REJECT 2>/dev/null || true
  ip6tables -D FORWARD -j REJECT 2>/dev/null || true
  ip6tables -P INPUT ACCEPT 2>/dev/null || true
  ip6tables -P FORWARD ACCEPT 2>/dev/null || true
fi

# Package Manager Bootstrap
if command -v apk >/dev/null 2>&1; then
  info "Configuring Alpine Linux (apk)..."
  apk update >/dev/null 2>&1 || true
  apk add --no-cache curl wget jq tar unzip ca-certificates bash openrc tzdata chrony iptables ip6tables >/dev/null 2>&1 || true
  rm -rf /var/cache/apk/* 2>/dev/null || true
elif command -v apt-get >/dev/null 2>&1; then
  info "Configuring Debian/Ubuntu (apt-get)..."
  export DEBIAN_FRONTEND=noninteractive
  export NEEDRESTART_MODE=a
  export NEEDRESTART_SUSPEND=1
  if [ -f /etc/needrestart/needrestart.conf ]; then
    sed -i "s/#\$nrconf{restart} = 'i';/\$nrconf{restart} = 'a';/g" /etc/needrestart/needrestart.conf 2>/dev/null || true
  fi

  # 检查基础运行依赖是否完备 (curl/wget, bash, tar, unzip)
  NEED_INSTALL=0
  if (! command -v curl >/dev/null 2>&1 && ! command -v wget >/dev/null 2>&1) || ! command -v bash >/dev/null 2>&1 || ! command -v tar >/dev/null 2>&1 || ! command -v unzip >/dev/null 2>&1; then
    NEED_INSTALL=1
  fi

  if [ "$NEED_INSTALL" -eq 1 ]; then
    info "检测到缺失核心组件，正在清理锁并更新软件源..."
    systemctl stop unattended-upgrades apt-daily.service apt-daily-upgrade.service 2>/dev/null || true
    killall -9 apt apt-get dpkg unattended-upgrade 2>/dev/null || true
    rm -f /var/lib/dpkg/lock* /var/lib/apt/lists/lock /var/cache/apt/archives/lock 2>/dev/null || true
    dpkg --configure -a 2>/dev/null || true

    APT_OPTS="-o Acquire::http::Timeout=10 -o Acquire::https::Timeout=10 -o Acquire::Retries=1 -o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold"
    if command -v timeout >/dev/null 2>&1; then
      timeout 30 apt-get update -qq $APT_OPTS 2>/dev/null || true
      timeout 60 apt-get install -y -qq $APT_OPTS curl wget jq tar unzip ca-certificates bash chrony iptables iproute2 dnsutils 2>/dev/null || true
    else
      apt-get update -qq $APT_OPTS 2>/dev/null || true
      apt-get install -y -qq $APT_OPTS curl wget jq tar unzip ca-certificates bash chrony iptables iproute2 dnsutils 2>/dev/null || true
    fi
  else
    info "Debian/Ubuntu 基础环境完备 (curl/tar/unzip/bash 就绪)，跳过 apt 阻塞更新！"
  fi
elif command -v dnf >/dev/null 2>&1; then
  info "Configuring RHEL/Fedora/Rocky (dnf)..."
  dnf install -y -q curl wget jq tar unzip ca-certificates bash chrony iptables iproute bind-utils >/dev/null 2>&1 || true
  dnf clean all >/dev/null 2>&1 || true
elif command -v yum >/dev/null 2>&1; then
  info "Configuring CentOS/RHEL (yum)..."
  yum install -y -q curl wget jq tar unzip ca-certificates bash chrony iptables iproute bind-utils >/dev/null 2>&1 || true
  yum clean all >/dev/null 2>&1 || true
elif command -v pacman >/dev/null 2>&1; then
  info "Configuring Arch Linux (pacman)..."
  pacman -Sy --noconfirm curl wget jq tar unzip ca-certificates bash chrony iptables iproute2 >/dev/null 2>&1 || true
  pacman -Sc --noconfirm >/dev/null 2>&1 || true
fi

# Ensure /bin/bash exists
if [ ! -x /bin/bash ] && command -v bash >/dev/null 2>&1; then
  ln -sf "$(command -v bash)" /bin/bash 2>/dev/null || true
fi

# Time Calibration (Reality requires time sync)
info "Calibrating server time via NTP..."
if command -v chronyd >/dev/null 2>&1; then
  if command -v timeout >/dev/null 2>&1; then
    timeout 5 chronyd -q 'server pool.ntp.org iburst' >/dev/null 2>&1 || true
  else
    chronyd -q 'server pool.ntp.org iburst' >/dev/null 2>&1 || true
  fi
elif command -v ntpdate >/dev/null 2>&1; then
  if command -v timeout >/dev/null 2>&1; then
    timeout 5 ntpdate -u pool.ntp.org >/dev/null 2>&1 || true
  else
    ntpdate -u pool.ntp.org >/dev/null 2>&1 || true
  fi
fi

# ==============================================================================
# BBR + fq 智能检测与启用 (支持优先启用 BBRv3 / BBR)
# ==============================================================================
info "正在检查 TCP 拥塞控制与队列算法 (BBR / fq)..."
CUR_CC="$(sysctl -n net.ipv4.tcp_congestion_control 2>/dev/null || cat /proc/sys/net/ipv4/tcp_congestion_control 2>/dev/null || echo '')"
CUR_QDISC="$(sysctl -n net.core.default_qdisc 2>/dev/null || cat /proc/sys/net/core/default_qdisc 2>/dev/null || echo '')"

BBR_STATUS=""
if echo "$CUR_CC" | grep -Eq '^(bbr|bbr3|bbrplus)$' && echo "$CUR_QDISC" | grep -Eq '^(fq|fq_pie|cake)$'; then
  info "检测到系统已开启 ${CUR_CC} + ${CUR_QDISC}，性能已达标，跳过安装！"
  BBR_STATUS="${CUR_CC}+${CUR_QDISC}"
else
  info "当前拥塞算法: ${CUR_CC:-未知}, 队列: ${CUR_QDISC:-未知}，准备激活最新 BBRv3 / BBR + fq..."

  # 1. 尝试探测并加载 BBRv3 / BBR 内核模块
  modprobe tcp_bbr3 2>/dev/null || true
  modprobe tcp_bbr 2>/dev/null || true

  # 2. 写入模块自启加载
  if [ -d /etc/modules-load.d ]; then
    echo "tcp_bbr3" > /etc/modules-load.d/99-bbr.conf 2>/dev/null || true
    echo "tcp_bbr" >> /etc/modules-load.d/99-bbr.conf 2>/dev/null || true
  fi
  if [ -f /etc/modules ]; then
    grep -q "tcp_bbr" /etc/modules 2>/dev/null || echo "tcp_bbr" >> /etc/modules 2>/dev/null || true
  fi

  # 3. 优选算法: bbr3 > bbr > bbrplus
  AVAIL_CC="$(sysctl -n net.ipv4.tcp_available_congestion_control 2>/dev/null || cat /proc/sys/net/ipv4/tcp_available_congestion_control 2>/dev/null || echo '')"
  TARGET_CC="bbr"
  if echo "$AVAIL_CC" | grep -qw "bbr3"; then
    TARGET_CC="bbr3"
    info "检测到内核原生支持最新一代 BBRv3，优先选定 bbr3！"
  elif echo "$AVAIL_CC" | grep -qw "bbr"; then
    TARGET_CC="bbr"
    info "选定 BBR 极速拥塞控制算法！"
  elif echo "$AVAIL_CC" | grep -qw "bbrplus"; then
    TARGET_CC="bbrplus"
    info "选定 BBRplus 拥塞控制算法！"
  else
    modprobe tcp_bbr 2>/dev/null || true
    TARGET_CC="bbr"
  fi

  # 4. 写入 sysctl 内核调优配置 (容错保护)
  mkdir -p /etc/sysctl.d 2>/dev/null || true
  cat > /etc/sysctl.d/99-bbr.conf <<EOF 2>/dev/null || true
net.core.default_qdisc = fq
net.ipv4.tcp_congestion_control = ${TARGET_CC}
EOF

  if [ -f /etc/sysctl.conf ]; then
    sed -i '/net.core.default_qdisc/d' /etc/sysctl.conf 2>/dev/null || true
    sed -i '/net.ipv4.tcp_congestion_control/d' /etc/sysctl.conf 2>/dev/null || true
    echo "net.core.default_qdisc = fq" >> /etc/sysctl.conf 2>/dev/null || true
    echo "net.ipv4.tcp_congestion_control = ${TARGET_CC}" >> /etc/sysctl.conf 2>/dev/null || true
  fi

  # 5. 应用生效
  sysctl -p /etc/sysctl.d/99-bbr.conf >/dev/null 2>&1 || sysctl -p >/dev/null 2>&1 || sysctl --system >/dev/null 2>&1 || true

  # 6. 回读并校验
  FINAL_CC="$(sysctl -n net.ipv4.tcp_congestion_control 2>/dev/null || cat /proc/sys/net/ipv4/tcp_congestion_control 2>/dev/null || echo '')"
  FINAL_QDISC="$(sysctl -n net.core.default_qdisc 2>/dev/null || cat /proc/sys/net/core/default_qdisc 2>/dev/null || echo '')"
  if echo "$FINAL_CC" | grep -Eq '^(bbr|bbr3|bbrplus)$'; then
    info "BBR 激活成功！当前内核运行状态: ${FINAL_CC} + ${FINAL_QDISC}"
    BBR_STATUS="${FINAL_CC}+${FINAL_QDISC}"
  else
    info "已配置 BBR+fq (受限容器环境反馈: ${FINAL_CC:-未知}+${FINAL_QDISC:-未知})"
    BBR_STATUS="${FINAL_CC}+${FINAL_QDISC}"
  fi
fi

NOW_UTC="$(date -u +%s)"
echo "PREFLIGHT_RESULT:{\"os\":\"$OS_NAME\",\"version\":\"$OS_VER\",\"arch\":\"$ARCH\",\"time\":$NOW_UTC,\"bbr\":\"$BBR_STATUS\"}"
'''

# ------------------------------------------------------------------------------
# Ecosystem Helpers: Live Node Fetching, Relay Push & Health Sync
# ------------------------------------------------------------------------------
def build_server_push_meta(server):
    """Build rich ecosystem metadata (probe binding, quota, expiry, host) for cf-node-manager-plus."""
    probe_id = (server.get("komari_uuid") or server.get("komari_name") or server.get("name") or "").strip()
    quota_gb = 0.0
    tl = server.get("traffic_limit")
    if tl not in (None, "", 0, "0"):
        try:
            tl_val = float(tl)
            # traffic_limit in Komari archive is stored in bytes (>= 10^6), convert to GB
            quota_gb = round(tl_val / (1024 ** 3), 2) if tl_val > 1048576 else round(tl_val, 2)
        except Exception:
            quota_gb = 0.0
    exp_raw = (server.get("expired_at") or "").strip()
    expire_str = exp_raw[:10] if len(exp_raw) >= 10 else exp_raw
    return {
        "probe_id": probe_id,
        "quota_gb": quota_gb,
        "expire": expire_str,
        "vps_id": str(server.get("id") or ""),
        "vps_host": (server.get("host") or "").strip(),
    }


def fetch_server_nodes_via_ssh(server, runner=None):
    """Fetch structured node links & Mihomo YAML from VPS via `sb json` (with `sb links` fallback)."""
    own_runner = False
    if runner is None:
        runner = SSHRunner(
            server.get("host"), server.get("port", 22), server.get("user", "root"),
            server.get("password"), server.get("private_key"), timeout=12
        )
        runner.connect()
        own_runner = True
    try:
        cmd = r'''
if [ -x /usr/local/bin/sb ]; then
  OUT_JSON="$(/usr/local/bin/sb json 2>/dev/null || true)"
  if echo "$OUT_JSON" | grep -q '"main_nodes"'; then
    echo "___SB_JSON_START___"
    printf '%s\n' "$OUT_JSON"
    echo "___SB_JSON_END___"
  else
    echo "___SB_LINKS_START___"
    /usr/local/bin/sb links 2>/dev/null || true
    echo "___SB_LINKS_END___"
    echo "___SB_MIHOMO_START___"
    cat /etc/sing-box/mihomo_proxies.yaml 2>/dev/null || true
    echo "___SB_MIHOMO_END___"
  fi
else
  echo "___SB_NOT_INSTALLED___"
fi
'''
        _, out = runner.run_cmd(cmd, timeout=20, pty=False)
        clean_out = strip_ansi(out or "")
        if "___SB_NOT_INSTALLED___" in clean_out:
            return {"success": False, "message": "该 VPS 尚未安装 /usr/local/bin/sb，请先执行部署"}

        if "___SB_JSON_START___" in clean_out and "___SB_JSON_END___" in clean_out:
            raw_json = clean_out.split("___SB_JSON_START___", 1)[1].split("___SB_JSON_END___", 1)[0].strip()
            data = json.loads(raw_json)
            data["fetched_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            return {"success": True, "data": data}

        # Fallback: parse `sb links` output
        main_nodes, argo_nodes, meta = [], [], {}
        if "___SB_LINKS_START___" in clean_out and "___SB_LINKS_END___" in clean_out:
            block = clean_out.split("___SB_LINKS_START___", 1)[1].split("___SB_LINKS_END___", 1)[0]
            sec = ""
            for ln in block.splitlines():
                s = ln.strip()
                if s in ("---MAIN_NODES---", "---ARGO_NODES---", "---META---"):
                    sec = s
                    continue
                if not s:
                    continue
                if sec == "---MAIN_NODES---":
                    main_nodes.append(s)
                elif sec == "---ARGO_NODES---":
                    argo_nodes.append(s)
                elif sec == "---META---" and "=" in s:
                    k, v = s.split("=", 1)
                    meta[k.strip()] = v.strip()
        mihomo = ""
        if "___SB_MIHOMO_START___" in clean_out and "___SB_MIHOMO_END___" in clean_out:
            mihomo = clean_out.split("___SB_MIHOMO_START___", 1)[1].split("___SB_MIHOMO_END___", 1)[0].strip()

        return {
            "success": True,
            "data": {
                "main_nodes": main_nodes,
                "argo_nodes": argo_nodes,
                "mihomo": mihomo,
                "argo": {
                    "mode": meta.get("argo_mode", server.get("argo_mode") or "off"),
                    "transport": meta.get("argo_transport", server.get("argo_transport") or "xhttp"),
                    "domain": meta.get("argo_domain", server.get("argo_domain") or ""),
                    "xhttp_mode": meta.get("argo_xhttp_mode", server.get("argo_xhttp_mode") or "stream-up"),
                    "xhttp_alpn": meta.get("argo_xhttp_alpn", "h3"),
                },
                "fetched_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            }
        }
    except Exception as e:
        return {"success": False, "message": f"提取节点信息失败: {e}"}
    finally:
        if own_runner:
            runner.close()


def relay_push_server_nodes(server, global_cfg, runner=None, log_cb=None):
    """Fetch live nodes from VPS over SSH and push them directly from panel to cf-node-manager-plus."""
    push_url = (global_cfg.get("push_url") or "").strip().rstrip("/")
    push_token = (global_cfg.get("push_token") or "").strip()
    if not push_url:
        return False, "未配置订阅管理面板地址 (push_url)", None
    if not REQUESTS_AVAILABLE:
        return False, "当前环境缺少 requests 模块，无法发起中转推送", None

    fetched = fetch_server_nodes_via_ssh(server, runner=runner)
    if not fetched.get("success"):
        return False, fetched.get("message", "拉取节点失败"), None

    ndata = fetched["data"]
    main_nodes = ndata.get("main_nodes") or []
    argo_nodes = ndata.get("argo_nodes") or []
    if not main_nodes and not argo_nodes:
        return False, "VPS 上未检测到任何有效节点链接", ndata

    server_name = server.get("name") or server.get("host") or "VPS"
    tag_main = (server.get("tag_main") or "").strip() or f"{server_name}本机"
    tag_argo = (server.get("tag_argo") or "").strip() or f"{server_name}优选"
    meta = build_server_push_meta(server)
    headers = {"Content-Type": "application/json"}
    if push_token:
        headers["Authorization"] = f"Bearer {push_token}"

    errs = []
    if argo_nodes:
        payload_a = {
            "tag": tag_argo,
            "nodes": "\n".join(argo_nodes),
            "enabled": True,
            "token": push_token,
            "replace": True,
            "sync": (len(main_nodes) == 0),
            "probe_id": meta["probe_id"],
            "quota_gb": meta["quota_gb"],
            "expire": meta["expire"],
            "vps_meta": {
                "vps_id": meta["vps_id"],
                "host": meta["vps_host"],
                "name": server_name,
                "kind": "argo",
                "argo_transport": (ndata.get("argo") or {}).get("transport") or server.get("argo_transport") or "xhttp",
                "argo_mode": (ndata.get("argo") or {}).get("mode") or server.get("argo_mode") or "fixed",
            },
        }
        try:
            r = requests.post(f"{push_url}/api/push_nodes", json=payload_a, headers=headers, timeout=20)
            rj = r.json() if r.content else {}
            if r.status_code != 200 or rj.get("status") != "success":
                errs.append(f"Argo推送失败(HTTP {r.status_code}: {rj.get('message', r.text[:100])})")
            elif log_cb:
                log_cb(f"[面板中转] Argo 节点 ({len(argo_nodes)} 个) 已推送至 [{tag_argo}]")
        except Exception as e:
            errs.append(f"Argo中转异常: {e}")

    if main_nodes:
        payload_m = {
            "tag": tag_main,
            "nodes": "\n".join(main_nodes),
            "enabled": False,
            "token": push_token,
            "replace": True,
            "sync": True,
            "probe_id": meta["probe_id"],
            "quota_gb": meta["quota_gb"],
            "expire": meta["expire"],
            "vps_meta": {
                "vps_id": meta["vps_id"],
                "host": meta["vps_host"],
                "name": server_name,
                "kind": "main",
            },
        }
        try:
            r = requests.post(f"{push_url}/api/push_nodes", json=payload_m, headers=headers, timeout=20)
            rj = r.json() if r.content else {}
            if r.status_code != 200 or rj.get("status") != "success":
                errs.append(f"主节点推送失败(HTTP {r.status_code}: {rj.get('message', r.text[:100])})")
            elif log_cb:
                log_cb(f"[面板中转] 主节点 ({len(main_nodes)} 个) 已推送至 [{tag_main}]")
        except Exception as e:
            errs.append(f"主节点中转异常: {e}")

    if errs:
        return False, "；".join(errs), ndata
    return True, f"面板中转推送成功 (主节点 {len(main_nodes)} + Argo {len(argo_nodes)})", ndata


def _pick_newer_status(disk_st, mem_st):
    """Compare checked_at timestamps and return whichever status dict is newer."""
    if not mem_st:
        return disk_st
    if not disk_st:
        return mem_st
    d_ts = str(disk_st.get("checked_at") or "")
    m_ts = str(mem_st.get("checked_at") or "")
    if not d_ts and isinstance(disk_st, dict):
        # isp_status stores checked_at per ISP sub-dict
        d_ts = max((str(v.get("checked_at") or "") for v in disk_st.values() if isinstance(v, dict)), default="")
    if not m_ts and isinstance(mem_st, dict):
        m_ts = max((str(v.get("checked_at") or "") for v in mem_st.values() if isinstance(v, dict)), default="")
    return mem_st if m_ts >= d_ts else disk_st


def sync_health_to_sub_panel(cfg=None, timeout=8):
    """Push lightweight VPS health/CN-reachability/expiry summary to cf-node-manager-plus."""
    if not REQUESTS_AVAILABLE:
        return False, "requests 模块未安装"
    if cfg is None:
        cfg = load_config()
    g = cfg.get("global", {})
    push_url = (g.get("push_url") or "").strip().rstrip("/")
    push_token = (g.get("push_token") or "").strip()
    if not push_url:
        return False, "未配置订阅面板地址"

    items = []
    with AUTO_STATUS_LOCK:
        auto_snap = {k: dict(v) for k, v in AUTO_STATUS.items()}
    for s in cfg.get("servers", []):
        sid = str(s.get("id") or "")
        st_mem = auto_snap.get(sid) or {}
        cn = _pick_newer_status(s.get("cn_status"), st_mem.get("cn_status")) or {}
        sz = _pick_newer_status(s.get("sz_status"), st_mem.get("sz_status")) or {}
        lcr = s.get("last_check_result") or {}
        if cn:
            reach = cn.get("reachable") if "reachable" in cn else cn.get("tcp_ok")
            cn_ok = bool(reach) and not bool(cn.get("proxy_port_blocked"))
            cn_ms = cn.get("tcp_ms") if cn.get("tcp_ms") is not None else cn.get("ping_ms")
        else:
            cn_ok = None
            cn_ms = None
        items.append({
            "vps_id": sid,
            "name": s.get("name") or s.get("host") or "",
            "host": s.get("host") or "",
            "tag_main": s.get("tag_main") or "",
            "tag_argo": s.get("tag_argo") or "",
            "status": s.get("status") or "idle",
            "singbox_running": lcr.get("singbox_running"),
            "argo_running": lcr.get("argo_running"),
            "xray_argo_running": lcr.get("xray_argo_running"),
            "argo_transport": lcr.get("argo_transport") or s.get("argo_transport") or "",
            "latency_ms": s.get("latency_ms"),
            "cn_ok": cn_ok,
            "cn_ms": cn_ms,
            "sz_verdict": sz.get("verdict") if sz else "",
            "expired_at": (s.get("expired_at") or "")[:10],
            "komari_uuid": s.get("komari_uuid") or "",
            "checked_at": lcr.get("checked_at") or cn.get("checked_at") or "",
        })
    headers = {"Content-Type": "application/json"}
    if push_token:
        headers["Authorization"] = f"Bearer {push_token}"
    try:
        r = requests.post(
            f"{push_url}/api/ecosystem/health_sync",
            json={"token": push_token, "servers": items, "synced_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")},
            headers=headers,
            timeout=timeout,
        )
        if r.status_code == 200:
            return True, r.json() if r.content else {"status": "success"}
        return False, f"HTTP {r.status_code}: {r.text[:120]}"
    except Exception as e:
        return False, str(e)


_INSTALL_SCRIPT_CACHE = {}
_INSTALL_SCRIPT_CACHE_LOCK = threading.Lock()
INSTALL_SCRIPT_CACHE_TTL = 60  # 秒：批量部署多台 VPS 时复用同一次 GitHub 拉取结果，避免高频限流


def _parse_github_raw_or_blob(url):
    """解析 GitHub raw/blob URL -> (owner, repo, ref, file_path) 或 None。"""
    try:
        pu = urllib.parse.urlparse((url or "").strip())
        host = (pu.hostname or "").lower()
        parts = [p for p in pu.path.split("/") if p]
        if host == "raw.githubusercontent.com" and len(parts) >= 4:
            # 兼容 /owner/repo/refs/heads/<branch>/<path> 与 /owner/repo/<ref>/<path>
            owner, repo = parts[0], parts[1]
            if len(parts) >= 6 and parts[2] == "refs" and parts[3] in ("heads", "tags"):
                ref = parts[4]
                fpath = "/".join(parts[5:])
            else:
                ref = parts[2]
                fpath = "/".join(parts[3:])
            return owner, repo, ref, fpath
        if host == "github.com" and len(parts) >= 5 and parts[2] in ("blob", "raw"):
            owner, repo, ref = parts[0], parts[1], parts[3]
            fpath = "/".join(parts[4:])
            return owner, repo, ref, fpath
    except Exception:
        pass
    return None


def _extract_script_version(content):
    m = re.search(r'Sing-box[^\n]{0,60}?(v\d+\.\d+(?:\.\d+)?)', content or '')
    return m.group(1) if m else ""


def _http_get_text(url, headers, timeout=20):
    """使用 requests（优先）或 urllib 执行 GET，返回 (status_code, text, err_str)。"""
    if REQUESTS_AVAILABLE:
        try:
            resp = requests.get(url, headers=headers, timeout=timeout)
            return resp.status_code, resp.text, ""
        except Exception as e:
            return 0, "", str(e)
    try:
        req = urllib.request.Request(url, headers=headers, method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8", errors="replace"), ""
    except urllib.error.HTTPError as e:
        return e.code, "", f"HTTP {e.code}"
    except Exception as e:
        return 0, "", str(e)


def fetch_install_script_on_panel(global_cfg, force_refresh=False, override_url=None, override_token=None):
    """
    在面板服务端拉取 sb-install-plus 的 install.sh（支持 GitHub 私有仓库 Fine-grained PAT、公开源与本地文件）。
    返回 (ok, content_or_err, meta_dict)。Token 仅驻留面板内存，永不写入日志或下发给目标 VPS。
    """
    g = global_cfg or {}
    script_url = (override_url if override_url is not None else g.get("install_script_url") or "").strip()
    if not script_url:
        script_url = "https://raw.githubusercontent.com/kzhx666/sb-install-plus/main/install.sh"
    token = (
        (override_token if override_token is not None else g.get("install_script_token"))
        or os.environ.get("GITHUB_SCRIPT_TOKEN")
        or os.environ.get("INSTALL_SCRIPT_TOKEN")
        or ""
    ).strip()

    # 1. 支持本地脚本直推模式：url 填 "local" / "file://..." 或本地文件路径
    local_candidates = []
    if script_url.lower() == "local":
        local_candidates = [os.path.join(DATA_DIR, "install.sh"), os.path.join(BASE_DIR, "install_sb.sh")]
    elif script_url.lower().startswith("file://"):
        local_candidates = [urllib.parse.unquote(script_url[7:])]
    elif os.path.isfile(script_url):
        local_candidates = [script_url]

    if local_candidates:
        for lp in local_candidates:
            if os.path.isfile(lp):
                try:
                    with open(lp, "r", encoding="utf-8", errors="replace") as f:
                        txt = f.read()
                    if len(txt) >= 500 and "Sing-box" in txt:
                        txt = txt.replace("\r\n", "\n").replace("\r", "\n")
                        return True, txt, {
                            "source": f"本地文件 ({os.path.basename(lp)})",
                            "size_bytes": len(txt.encode("utf-8")),
                            "lines": txt.count("\n") + 1,
                            "version": _extract_script_version(txt),
                            "private_mode": False,
                            "cached": False,
                        }
                except Exception as e:
                    return False, f"读取本地脚本失败 ({lp}): {e}", {"private_mode": False}
        return False, f"未找到本地安装脚本文件（请放置到 {os.path.join(DATA_DIR, 'install.sh')}）", {"private_mode": False}

    pu = urllib.parse.urlparse(script_url)
    if pu.scheme not in ("http", "https") or not pu.netloc:
        return False, "脚本源地址格式无效，仅支持 http(s):// URL 或 local", {"private_mode": bool(token)}

    tok_fp = hashlib.sha256(token.encode("utf-8")).hexdigest()[:16] if token else "public"
    cache_key = (script_url, tok_fp)
    now = time.time()
    if not force_refresh:
        with _INSTALL_SCRIPT_CACHE_LOCK:
            cached = _INSTALL_SCRIPT_CACHE.get(cache_key)
            if cached and (now - cached["ts"] < INSTALL_SCRIPT_CACHE_TTL):
                meta = dict(cached["meta"])
                meta["cached"] = True
                return True, cached["content"], meta

    # 2. 构造拉取通道列表（私有仓库优先走官方 GitHub Contents API，无 CDN 缓存延迟且完全支持 Fine-grained PAT）
    gh_info = _parse_github_raw_or_blob(script_url)
    attempts = []
    base_ua = "vps-cluster-manager/1.0"
    if gh_info:
        owner, repo, ref, fpath = gh_info
        api_url = f"https://api.github.com/repos/{owner}/{repo}/contents/{fpath}?ref={urllib.parse.quote(ref, safe='')}"
        raw_url = f"https://raw.githubusercontent.com/{owner}/{repo}/{ref}/{fpath}"
        api_headers = {
            "User-Agent": base_ua,
            "Accept": "application/vnd.github.raw+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "Cache-Control": "no-cache",
        }
        raw_headers = {
            "User-Agent": base_ua,
            "Accept": "application/vnd.github.v3.raw",
            "Cache-Control": "no-cache",
        }
        if token:
            api_headers["Authorization"] = f"Bearer {token}"
            raw_headers["Authorization"] = f"Bearer {token}"
            attempts.append(("GitHub Contents API (私有鉴权)", api_url, api_headers))
            attempts.append(("GitHub Raw (私有鉴权)", raw_url, raw_headers))
        else:
            attempts.append(("GitHub Raw", f"{raw_url}?t={int(now)}", raw_headers))
            attempts.append(("GitHub Contents API", api_url, api_headers))
    else:
        hdrs = {"User-Agent": base_ua, "Cache-Control": "no-cache"}
        if token:
            hdrs["Authorization"] = f"Bearer {token}"
        attempts.append(("自定义脚本源" + (" (Bearer鉴权)" if token else ""), script_url, hdrs))

    errors = []
    for label, target_u, hdrs in attempts:
        code, body, err = _http_get_text(target_u, hdrs, timeout=20)
        if code == 200 and body and len(body) >= 1000 and "Sing-box" in body:
            clean_txt = body.replace("\r\n", "\n").replace("\r", "\n")
            meta = {
                "source": label,
                "size_bytes": len(clean_txt.encode("utf-8")),
                "lines": clean_txt.count("\n") + 1,
                "version": _extract_script_version(clean_txt),
                "private_mode": bool(token),
                "cached": False,
            }
            with _INSTALL_SCRIPT_CACHE_LOCK:
                _INSTALL_SCRIPT_CACHE[cache_key] = {"ts": time.time(), "content": clean_txt, "meta": meta}
            # 同步保存一份受保护的本地离线缓存快照
            try:
                cache_file = os.path.join(DATA_DIR, ".sb_install_cache.sh")
                os.makedirs(DATA_DIR, exist_ok=True)
                with open(cache_file, "w", encoding="utf-8") as cf:
                    cf.write(clean_txt)
                _chmod_600(cache_file)
            except Exception:
                pass
            return True, clean_txt, meta
        if code == 401:
            errors.append(f"{label}: HTTP 401 (Token 无效或已过期)")
        elif code == 403:
            errors.append(f"{label}: HTTP 403 (Token 缺少该仓库 Contents: Read-only 权限或触发限流)")
        elif code == 404:
            if token:
                errors.append(f"{label}: HTTP 404 (仓库/分支/路径不存在，或 Fine-grained PAT 未勾选该私有仓库)")
            else:
                errors.append(f"{label}: HTTP 404 (若为私有仓库，请填写 GitHub Fine-grained PAT)")
        elif code == 200:
            errors.append(f"{label}: 返回内容校验失败（非有效 Sing-box 安装脚本）")
        else:
            errors.append(f"{label}: {err or f'HTTP {code}'}")

    return False, "；".join(errors) or "拉取脚本失败", {"private_mode": bool(token)}


# ------------------------------------------------------------------------------
# Worker: Single Server Deployment
# ------------------------------------------------------------------------------
def deploy_server_worker(task_id, server_id):
    cfg = load_config()
    server = next((s for s in cfg.get("servers", []) if str(s.get("id")) == str(server_id)), None)
    if not server:
        finish_task(task_id, success=False, error=f"未找到服务器 ID: {server_id}")
        return

    global_cfg = cfg.get("global", {})
    host = server.get("host")
    port = server.get("port", 22)
    user = server.get("user", "root")
    pwd = server.get("password")
    key = server.get("private_key")
    server_name = server.get("name", host)

    append_task_log(task_id, f"正在连接目标服务器 [{server_name}] ({host}:{port})...", step="连接服务器", progress=10)

    runner = SSHRunner(host, port, user, pwd, key)
    try:
        runner.connect()
        append_task_log(task_id, "SSH 连接成功！开始环境检查与底层依赖自举...", step="底层环境自举", progress=20)

        # 1. Run Pre-flight Bootstrap
        def log_cb(line):
            append_task_log(task_id, line)

        code, out = runner.run_cmd(BOOTSTRAP_SCRIPT, log_callback=log_cb, timeout=180)
        if code != 0:
            raise Exception(f"环境自举脚本执行失败 (退出代码: {code})")

        # Parse preflight result
        preflight_info = {}
        for line in out.splitlines():
            if line.startswith("PREFLIGHT_RESULT:"):
                try:
                    preflight_info = json.loads(line.replace("PREFLIGHT_RESULT:", "").strip())
                except Exception:
                    pass

        os_str = f"{preflight_info.get('os', 'Linux')} {preflight_info.get('version', '')}".strip()
        arch_str = preflight_info.get('arch', 'x86_64')
        bbr_str = preflight_info.get('bbr', '')
        bbr_log = f", 内核拥塞控制 [{bbr_str}]" if bbr_str else ""
        append_task_log(task_id, f"环境自举完成: 操作系统 [{os_str}], 架构 [{arch_str}]{bbr_log}, 时间已完成 NTP 校准", step="端口与环境准备", progress=40)

        # 2. Port Calculation
        port_info = calculate_ports(server, global_cfg)
        append_task_log(task_id, f"端口策略已就绪: {port_info['allocated_summary']}", progress=50)

        # 3. Assemble Environment Variables
        script_url = global_cfg.get("install_script_url", "https://raw.githubusercontent.com/kzhx666/sb-install-plus/main/install.sh")
        push_url = global_cfg.get("push_url", "")
        push_token = global_cfg.get("push_token", "")
        auto_push = 1 if global_cfg.get("auto_push", True) else 0

        tag_main = server.get("tag_main", "").strip()
        if not tag_main or tag_main == server_name or tag_main == server.get("host"):
            tag_main = f"{server_name}本机"

        tag_argo = server.get("tag_argo", "").strip()
        if not tag_argo or tag_argo.endswith("-Argo") or tag_argo == server_name or tag_argo == server.get("host"):
            tag_argo = f"{server_name}优选"

        custom_domain = server.get("domain", "").strip()
        cf_dns_token = global_cfg.get("cf_dns_token", "").strip()

        argo_enabled = server.get("argo_enabled", False)
        argo_domain = server.get("argo_domain", "").strip()
        argo_token = clean_argo_token(server.get("argo_token", ""))
        argo_is_on = bool(argo_enabled) and str(argo_enabled).lower() not in ('false', '0', '')

        def _exp(k, v):
            return f"export {k}={shlex.quote(str(v))}"

        push_meta = build_server_push_meta(server)
        env_exports = [
            "export AUTO_INSTALL=1",
            _exp("AUTO_PUSH", auto_push),
            _exp("PUSH_URL", push_url),
            _exp("PUSH_TOKEN", push_token),
            _exp("PUSH_TAG_MAIN", tag_main),
            _exp("PUSH_TAG_ARGO", tag_argo),
            _exp("PUSH_PROBE_ID", push_meta['probe_id']),
            _exp("PUSH_QUOTA_GB", push_meta['quota_gb']),
            _exp("PUSH_EXPIRE", push_meta['expire']),
            _exp("PUSH_VPS_ID", push_meta['vps_id']),
            _exp("PUSH_VPS_HOST", push_meta['vps_host'])
        ]

        # Port mapping
        if port_info["mode"] == "nat":
            env_exports.append(_exp("PORT_REALITY", port_info['p_reality']))
            env_exports.append(_exp("PORT_HY2", port_info['p_hy2']))
            env_exports.append(_exp("PORT_TUIC", port_info['p_tuic']))
            env_exports.append(_exp("PORT_ANYTLS", port_info['p_anytls']))
            env_exports.append(_exp("PORT_SNELL", port_info['p_snell']))
            env_exports.append(_exp("SB_HOP_RANGE", port_info["hop_range"] or ""))
        else:
            if port_info.get("hop_range"):
                env_exports.append(_exp("SB_HOP_RANGE", port_info['hop_range']))

        # Protocols (Reality / Hy2 / TUIC / AnyTLS / Snell v6)
        protocols = global_cfg.get("default_protocols", {})
        env_exports.append(f"export SB_ENABLE_REALITY={1 if protocols.get('reality', True) else 0}")
        env_exports.append(f"export SB_ENABLE_HY2={1 if protocols.get('hy2', True) else 0}")
        env_exports.append(f"export SB_ENABLE_TUIC={1 if protocols.get('tuic', True) else 0}")
        env_exports.append(f"export SB_ENABLE_ANYTLS={1 if protocols.get('anytls', False) else 0}")
        env_exports.append(f"export SB_ENABLE_SNELL={1 if protocols.get('snell', False) else 0}")
        snell_mode = (server.get("snell_mode") or global_cfg.get("default_snell_mode") or "default").strip()
        if snell_mode not in ("default", "unshaped", "unsafe-raw"):
            snell_mode = "default"
        env_exports.append(_exp("SB_SNELL_MODE", snell_mode))

        # WARP mode (server override or global default)
        warp_mode = (server.get("warp_mode") or "").strip()
        if not warp_mode:
            warp_mode = (global_cfg.get("default_warp_mode") or "off").strip()
        if warp_mode in ("ai", "v4", "v6", "all"):
            env_exports.append("export SB_ENABLE_WARP=1")
            env_exports.append(_exp("SB_WARP_MODE", warp_mode))
        else:
            env_exports.append("export SB_ENABLE_WARP=0")
            env_exports.append("export SB_WARP_MODE='ai'")

        # Reality SNI (custom or auto-select)
        reality_sni = server.get("reality_sni", "").strip()
        if reality_sni:
            env_exports.append(_exp("REALITY_SNI", reality_sni))

        # Domain & ACME
        if custom_domain:
            env_exports.append(_exp("INPUT_DOMAIN", custom_domain))
            if cf_dns_token:
                env_exports.append("export SB_ACME_MODE='dns'")
                env_exports.append(_exp("SB_CF_TOKEN", cf_dns_token))
            else:
                env_exports.append("export SB_ACME_MODE='standalone'")

        # Argo (supports XHTTP+H3+stream-up / Both / VLESS+Trojan WS; fixed & quick tunnel + http2/quic/auto)
        argo_mode = (server.get("argo_mode") or "").strip()
        if not argo_mode:
            argo_mode = "fixed" if (argo_domain and argo_token) else "quick"
        argo_protocol = (server.get("argo_protocol") or global_cfg.get("default_argo_protocol") or "http2").strip()
        if argo_protocol not in ("http2", "quic", "auto"):
            argo_protocol = "http2"
        argo_transport = (server.get("argo_transport") or global_cfg.get("default_argo_transport") or "xhttp").strip().lower()
        if argo_transport not in ("xhttp", "both", "ws"):
            argo_transport = "xhttp"
        argo_xhttp_mode = (server.get("argo_xhttp_mode") or global_cfg.get("default_argo_xhttp_mode") or "stream-up").strip().lower()
        if argo_xhttp_mode not in ("stream-up", "auto", "packet-up", "stream-one"):
            argo_xhttp_mode = "stream-up"
        argo_xhttp_alpn = (server.get("argo_xhttp_alpn") or global_cfg.get("default_argo_xhttp_alpn") or "h3").strip() or "h3"

        trans_label_map = {
            "xhttp": f"VLESS+XHTTP+H3+{argo_xhttp_mode}",
            "both": f"XHTTP+H3+{argo_xhttp_mode} & WS 全协议同开",
            "ws": "VLESS+Trojan WS 0-RTT"
        }
        trans_label = trans_label_map.get(argo_transport, argo_transport)

        argo_active = False
        if argo_is_on and argo_mode == "quick":
            argo_active = True
            env_exports.append("export SB_ARGO_DISABLE=0")
            env_exports.append("export SB_ARGO_MODE='quick'")
            env_exports.append(_exp("SB_ARGO_PROTOCOL", argo_protocol))
            env_exports.append("export SB_ARGO_DOMAIN=''")
            env_exports.append("export SB_ARGO_TOKEN=''")
            env_exports.append(_exp("SB_ARGO_TRANSPORT", argo_transport))
            env_exports.append(_exp("ARGO_TRANSPORT", argo_transport))
            env_exports.append(_exp("SB_ARGO_XHTTP_MODE", argo_xhttp_mode))
            env_exports.append(_exp("SB_ARGO_XHTTP_ALPN", argo_xhttp_alpn))
            argo_status_desc = f"已启用 (Quick Tunnel 临时隧道 | {argo_protocol} | {trans_label})"
        elif argo_is_on and argo_domain and argo_token:
            argo_active = True
            env_exports.append("export SB_ARGO_DISABLE=0")
            env_exports.append("export SB_ARGO_MODE='fixed'")
            env_exports.append(_exp("SB_ARGO_PROTOCOL", argo_protocol))
            env_exports.append(_exp("SB_ARGO_DOMAIN", argo_domain))
            env_exports.append(_exp("SB_ARGO_TOKEN", argo_token))
            env_exports.append(_exp("SB_ARGO_TRANSPORT", argo_transport))
            env_exports.append(_exp("ARGO_DOMAIN", argo_domain))
            env_exports.append(_exp("ARGO_TOKEN", argo_token))
            env_exports.append(_exp("ARGO_TRANSPORT", argo_transport))
            env_exports.append(_exp("SB_ARGO_XHTTP_MODE", argo_xhttp_mode))
            env_exports.append(_exp("SB_ARGO_XHTTP_ALPN", argo_xhttp_alpn))
            argo_status_desc = f"已启用 ({argo_domain} | {argo_protocol} | {trans_label})"
        else:
            env_exports.append("export SB_ARGO_DISABLE=1")
            env_exports.append("export SB_ARGO_MODE='off'")
            env_exports.append("export SB_ARGO_DOMAIN=''")
            env_exports.append("export SB_ARGO_TOKEN=''")
            argo_status_desc = "未启用"

        append_task_log(task_id, f"部署参数就绪: 端口策略 [{port_info['allocated_summary']}], Argo 隧道 [{argo_status_desc}]", progress=55)

        # 优先在面板本机拉取脚本（私有仓库使用 Fine-grained PAT，Token 永不下发至目标 VPS），经 SFTP/SSH 通道直推
        has_priv_token = bool(
            (global_cfg.get("install_script_token") or os.environ.get("GITHUB_SCRIPT_TOKEN") or os.environ.get("INSTALL_SCRIPT_TOKEN") or "").strip()
        )
        ok_dl, script_body_or_err, dl_meta = fetch_install_script_on_panel(global_cfg)
        remote_script = f"/tmp/sb_install_{uuid.uuid4().hex[:8]}.sh"
        q_rscript = shlex.quote(remote_script)

        if ok_dl:
            try:
                via = runner.upload_text(remote_script, script_body_or_err, mode=0o700, timeout=60)
                ver_tag = f" {dl_meta['version']}" if dl_meta.get('version') else ""
                kb = round(dl_meta.get("size_bytes", 0) / 1024.0, 1)
                cache_tag = "·命中缓存" if dl_meta.get("cached") else ""
                append_task_log(
                    task_id,
                    f"[OK] 面板已安全拉取部署脚本{ver_tag} ({dl_meta.get('source', '')}{cache_tag}, {kb} KB)，并通过 {via} 直推至目标 VPS（Token 零暴露）",
                    progress=58,
                )
            except Exception as ue:
                append_task_log(task_id, f"[ERR] 脚本推送至目标 VPS 失败: {ue}", step="推送异常", progress=100)
                raise RuntimeError(f"通过 SSH 推送部署脚本失败: {ue}")

            deploy_cmd = f"""
{chr(10).join(env_exports)}
/bin/bash {q_rscript} --auto
INSTALL_CODE=$?
rm -f {q_rscript}
if [ "$INSTALL_CODE" -ne 0 ]; then
  echo "部署脚本执行失败，退出代码: $INSTALL_CODE"
  exit "$INSTALL_CODE"
fi
"""
        elif has_priv_token or script_url.lower() == "local" or script_url.lower().startswith("file://"):
            # 私有仓库模式/本地模式拉取失败时必须明确报错，绝不向目标 VPS 泄露 Token 或回退公开源
            raise RuntimeError(f"面板拉取私有部署脚本失败: {script_body_or_err}")
        else:
            # 公开仓库且面板机无法访问 GitHub（如国内机部署面板）时，自动回退由目标海外 VPS 直接拉取公开源
            append_task_log(task_id, f"[WARN] 面板直拉公开源失败 ({script_body_or_err})，自动切换由目标 VPS 直接拉取公开脚本...", progress=57)
            ts = int(time.time())
            q_surl = shlex.quote(script_url)
            deploy_cmd = f"""
{chr(10).join(env_exports)}
BASE_SURL={q_surl}
INSTALL_URLS="${{BASE_SURL}}?t={ts} ${{BASE_SURL}} https://fastly.jsdelivr.net/gh/kzhx666/sb-install-plus@main/install.sh https://cdn.jsdelivr.net/gh/kzhx666/sb-install-plus@main/install.sh"

DL_OK=0
for u in $INSTALL_URLS; do
  echo "正在获取部署脚本: $u ..."
  if curl -fsSL --connect-timeout 8 -m 30 "$u" -o {q_rscript} 2>/dev/null || wget -q -T 20 -O {q_rscript} "$u" 2>/dev/null; then
    if [ -s {q_rscript} ] && grep -q "Sing-box" {q_rscript} 2>/dev/null; then
      DL_OK=1
      echo "部署脚本拉取成功并校验通过！"
      break
    fi
  fi
done

if [ "$DL_OK" -ne 1 ]; then
  echo "错误: 所有镜像源均无法拉取 Sing-box 安装脚本，请检查 VPS 国际互联网连接！"
  exit 1
fi

chmod +x {q_rscript}
/bin/bash {q_rscript} --auto
INSTALL_CODE=$?
rm -f {q_rscript}
if [ "$INSTALL_CODE" -ne 0 ]; then
  echo "部署脚本执行失败，退出代码: $INSTALL_CODE"
  exit "$INSTALL_CODE"
fi
"""
        append_task_log(task_id, "开始执行 Sing-box 核心协议集群自动化部署...", step="部署 Sing-box 极速核心", progress=60)
        code, out = runner.run_cmd(deploy_cmd, log_callback=log_cb, timeout=800)
        if code != 0:
            raise Exception(f"安装脚本执行返回非 0 状态码 ({code})")

        append_task_log(task_id, "部署执行完毕！正在验证服务运行状态与提取节点凭证...", step="验证服务状态", progress=90)

        # Check service status
        check_cmd = r'''
if systemctl is-active sing-box >/dev/null 2>&1; then echo "active";
elif command -v rc-service >/dev/null 2>&1 && rc-service sing-box status 2>/dev/null | grep -qi "started"; then echo "active";
elif [ -x /etc/init.d/sing-box ] && /etc/init.d/sing-box status 2>/dev/null | grep -qi "started"; then echo "active";
elif pidof sing-box >/dev/null 2>&1 || pgrep -f "sing-box" >/dev/null 2>&1; then echo "active";
elif [ -f /run/sing-box.pid ] && kill -0 "$(cat /run/sing-box.pid 2>/dev/null)" 2>/dev/null; then echo "active";
else rc-service sing-box status 2>/dev/null || systemctl is-active sing-box 2>/dev/null || echo "inactive"; fi
'''
        c_code, c_out = runner.run_cmd(check_cmd, timeout=10)
        c_lower = c_out.lower()
        is_running = any(k in c_lower for k in ("active", "started", "running")) or any(s.strip().isdigit() for s in c_out.splitlines() if s.strip())

        # Check cloudflared & xray-argo services if Argo is enabled
        detected_argo_domain = ""
        xray_running = False
        if argo_active:
            cf_check = r'''
if systemctl is-active cloudflared >/dev/null 2>&1; then echo "CF:active";
elif command -v rc-service >/dev/null 2>&1 && rc-service cloudflared status 2>/dev/null | grep -qi "started"; then echo "CF:active";
elif [ -x /etc/init.d/cloudflared ] && /etc/init.d/cloudflared status 2>/dev/null | grep -qi "started"; then echo "CF:active";
elif pidof cloudflared >/dev/null 2>&1 || pgrep -f "cloudflared" >/dev/null 2>&1; then echo "CF:active";
else echo "CF:inactive"; fi
if systemctl is-active xray-argo >/dev/null 2>&1 || pgrep -f "xray-argo" >/dev/null 2>&1; then echo "XR:active"; else echo "XR:inactive"; fi
grep -E '^SB_ARGO_DOMAIN=' /etc/sing-box/.sb_state 2>/dev/null | head -n1 || true
'''
            _, cf_out = runner.run_cmd(cf_check, timeout=10)
            cf_running = "CF:active" in (cf_out or "")
            xray_running = "XR:active" in (cf_out or "")
            m_dom = re.search(r'SB_ARGO_DOMAIN="([^"]*)"', cf_out or "")
            if m_dom and m_dom.group(1).strip():
                detected_argo_domain = m_dom.group(1).strip()
            if cf_running:
                dom_tip = f" ({detected_argo_domain})" if detected_argo_domain else ""
                xr_tip = " | Xray-XHTTP 伴侣运行中" if (argo_transport in ("xhttp", "both") and xray_running) else ""
                append_task_log(task_id, f"Cloudflare Argo 隧道守护进程已连接并正常在线{dom_tip}{xr_tip}！", progress=93)
            else:
                append_task_log(task_id, "提示: Cloudflare Argo 隧道守护进程未处于 active 状态，请检查 Token 权限或服务日志", progress=93)

        push_meta_m = re.search(r'\[PUSH_META\]\s+ok=(\d+)\s+argo_domain=([^\s]*)\s+main_count=(\d+)', out or '')
        push_ok_flag = None
        push_msg_str = ""
        if push_meta_m:
            push_ok_flag = (push_meta_m.group(1) == '1')
            if push_meta_m.group(2).strip():
                detected_argo_domain = push_meta_m.group(2).strip()
            push_msg_str = "部署自动推送成功" if push_ok_flag else "部署自动推送失败"
        elif "节点已成功推送到节点管理平台" in (out or ""):
            push_ok_flag = True
            push_msg_str = "部署自动推送成功"
        elif "节点推送未完全成功" in (out or ""):
            push_ok_flag = False
            push_msg_str = "部署自动推送失败"

        # Cache structured node links & Mihomo YAML; auto-fallback to panel Relay Push if direct VPS push failed
        cached_nodes_data = None
        if auto_push and push_url and push_ok_flag is False:
            append_task_log(task_id, "VPS 直连订阅面板推送失败，自动启动【集群面板中转推送】兜底...", step="面板中转补推", progress=96)
            rel_ok, rel_msg, rel_data = relay_push_server_nodes(server, global_cfg, runner=runner, log_cb=log_cb)
            cached_nodes_data = rel_data
            if rel_ok:
                push_ok_flag = True
                push_msg_str = f"面板中转推送成功 ({rel_msg})"
                append_task_log(task_id, f"[OK] {push_msg_str}", progress=98)
            else:
                push_msg_str = f"直推与中转均失败: {rel_msg}"
                append_task_log(task_id, f"[WARN] {push_msg_str}", progress=98)
        else:
            fetched_nodes = fetch_server_nodes_via_ssh(server, runner=runner)
            if fetched_nodes.get("success"):
                cached_nodes_data = fetched_nodes.get("data")

        # Update server state in config
        with config_lock:
            cur_cfg = load_config()
            for s in cur_cfg.get("servers", []):
                if str(s.get("id")) == str(server_id):
                    s["status"] = "online" if is_running else "warning"
                    s["os_info"] = f"{os_str} ({arch_str})"
                    if bbr_str:
                        s["bbr_info"] = bbr_str
                    if detected_argo_domain and argo_mode == "quick":
                        s["argo_domain"] = detected_argo_domain
                    if cached_nodes_data:
                        s["cached_nodes_data"] = cached_nodes_data
                    if push_ok_flag is not None:
                        s["last_push_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                        s["last_push_status"] = "success" if push_ok_flag else "error"
                        s["last_push_msg"] = push_msg_str or ("部署自动推送成功" if push_ok_flag else "部署自动推送失败 (已入重试队列)")
                    s["last_deployed"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                    s["last_check_result"] = {
                        "singbox_running": is_running,
                        "argo_running": cf_running if argo_active else False,
                        "xray_argo_running": xray_running if argo_active else False,
                        "argo_transport": argo_transport if argo_active else "",
                        "bbr": bbr_str,
                        "checked_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                    }
                    break
            save_config_unlocked(cur_cfg)

        status_msg = "服务正常运行并成功推送到面板！" if is_running else "服务部署已完成，但进程状态需关注！"
        append_task_log(task_id, f"恭喜！[{server_name}] {status_msg}", step="部署完成", progress=100)
        finish_task(task_id, success=True)

    except Exception as e:
        append_task_log(task_id, f"部署遇到错误: {str(e)}", step="部署异常", progress=100)
        finish_task(task_id, success=False, error=str(e))
        with config_lock:
            cur_cfg = load_config()
            for s in cur_cfg.get("servers", []):
                if str(s.get("id")) == str(server_id):
                    s["status"] = "error"
                    s["last_error"] = str(e)
                    break
            save_config_unlocked(cur_cfg)
    finally:
        runner.close()

# ------------------------------------------------------------------------------
# Security Infrastructure: Authentication, Sessions & Anti-Scanning Rate Limiting
# ------------------------------------------------------------------------------
def get_secret_key():
    key_paths = [
        os.path.join(ETC_BACKUP_DIR, '.secret_key'),
        os.path.join(DATA_DIR, '.secret_key')
    ]
    for p in key_paths:
        if os.path.exists(p):
            try:
                with open(p, 'r', encoding='utf-8') as f:
                    k = f.read().strip()
                    if k:
                        return k
            except Exception:
                pass
    k = uuid.uuid4().hex + uuid.uuid4().hex
    for p in key_paths:
        try:
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, 'w', encoding='utf-8') as f:
                f.write(k)
            _chmod_600(p)
            break
        except Exception:
            pass
    return k

SECRET_KEY = get_secret_key()

FAILED_ATTEMPTS = {}
FAILED_LOCKS = {}
RATE_LIMIT_LOCK = threading.Lock()
TRUST_PROXY = os.environ.get("TRUST_PROXY", "").strip().lower() in ("1", "true", "yes")

def get_client_ip():
    if TRUST_PROXY:
        xff = request.headers.get('X-Forwarded-For', '').split(',')[0].strip()
        if xff:
            return xff
    return (request.remote_addr or '0.0.0.0').strip()

def check_ip_rate_limit(ip):
    now = time.time()
    with RATE_LIMIT_LOCK:
        if ip in FAILED_LOCKS:
            if now < FAILED_LOCKS[ip]:
                remaining = int(FAILED_LOCKS[ip] - now)
                return False, f"登录失败过多，安全网关已临时阻断该 IP，请 {remaining} 秒后再试"
            else:
                del FAILED_LOCKS[ip]
                FAILED_ATTEMPTS.pop(ip, None)
    return True, ""

def record_failed_attempt(ip):
    now = time.time()
    with RATE_LIMIT_LOCK:
        if len(FAILED_ATTEMPTS) > 2048:
            expired_ips = [k for k, v in FAILED_ATTEMPTS.items() if not v or now - v[-1] >= 60]
            for k in expired_ips:
                FAILED_ATTEMPTS.pop(k, None)
            if len(FAILED_ATTEMPTS) > 2048:
                FAILED_ATTEMPTS.clear()
        if len(FAILED_LOCKS) > 2048:
            for k in [k for k, exp in FAILED_LOCKS.items() if now >= exp]:
                FAILED_LOCKS.pop(k, None)
        attempts = [t for t in FAILED_ATTEMPTS.get(ip, []) if now - t < 60]
        attempts.append(now)
        FAILED_ATTEMPTS[ip] = attempts
        if len(attempts) >= 5:
            FAILED_LOCKS[ip] = now + 60
            return 60
    return 0

def record_successful_attempt(ip):
    with RATE_LIMIT_LOCK:
        FAILED_ATTEMPTS.pop(ip, None)
        FAILED_LOCKS.pop(ip, None)

def get_admin_password():
    env_pwd = os.environ.get("ADMIN_PASSWORD", "").strip()
    if env_pwd:
        return env_pwd
    cfg = load_config()
    return (cfg.get("global", {}).get("admin_password") or "").strip()

def is_auth_configured():
    return bool(get_admin_password())

def get_login_path():
    cfg = load_config()
    p = (cfg.get("global", {}).get("login_path") or "login").strip().lstrip('/')
    return p if p else "login"

def is_stealth_mode():
    cfg = load_config()
    return bool(cfg.get("global", {}).get("stealth_mode", False))

def create_auth_token(password):
    ts = str(int(time.time()))
    pwd_hash = hashlib.sha256(password.encode('utf-8')).hexdigest()[:16]
    payload = f"{ts}:{pwd_hash}"
    sig = hmac.new(SECRET_KEY.encode('utf-8'), payload.encode('utf-8'), hashlib.sha256).hexdigest()[:16]
    return f"{payload}:{sig}"

def verify_auth_token(token, password):
    if not token or not password:
        return False
    parts = token.split(':')
    if len(parts) != 3:
        return False
    ts, pwd_hash, sig = parts
    try:
        created_time = int(ts)
    except ValueError:
        return False
    if time.time() - created_time > 86400 * 30:
        return False
    expected_payload = f"{ts}:{pwd_hash}"
    expected_sig = hmac.new(SECRET_KEY.encode('utf-8'), expected_payload.encode('utf-8'), hashlib.sha256).hexdigest()[:16]
    if not hmac.compare_digest(sig, expected_sig):
        return False
    current_hash = hashlib.sha256(password.encode('utf-8')).hexdigest()[:16]
    return hmac.compare_digest(pwd_hash, current_hash)

def is_authenticated():
    current_pwd = get_admin_password()
    if not current_pwd:
        return False

    # 1. Cookie Session
    cookie_token = request.cookies.get('auth_session')
    if cookie_token and verify_auth_token(cookie_token, current_pwd):
        return True

    # 2. Authorization Header
    auth_h = request.headers.get('Authorization', '').strip()
    if auth_h:
        token = auth_h[7:].strip() if auth_h.lower().startswith('bearer ') else auth_h
        if token:
            if hmac.compare_digest(token, current_pwd):
                return True
            if verify_auth_token(token, current_pwd):
                return True

    # 3. Custom Headers
    api_key = request.headers.get('X-API-Key', '').strip() or request.headers.get('X-Token', '').strip()
    if api_key and hmac.compare_digest(api_key, current_pwd):
        return True

    # 4. URL query: ?token=<token>
    query_tok = request.args.get('token', '').strip()
    if query_tok and hmac.compare_digest(query_tok, current_pwd):
        return True

    return False

@app.before_request
def require_authentication():
    # Always allow static files & browser favicon
    if request.path.startswith('/static') or request.path == '/favicon.ico':
        return None

    cur_login_path = '/' + get_login_path()

    # Dynamic check for configured login path
    if request.path == cur_login_path:
        if is_authenticated():
            return redirect('/')
        return render_template('login.html', is_configured=is_auth_configured(), login_path=get_login_path())

    # Authentication API endpoints & logout
    if request.path in ['/api/login', '/api/init_auth', '/logout', '/api/fx']:
        return None

    # Block rate-limited IPs when presenting explicit header/query credentials
    has_explicit_cred = bool(
        request.headers.get('Authorization')
        or request.headers.get('X-API-Key')
        or request.headers.get('X-Token')
        or request.args.get('token')
    )
    if has_explicit_cred:
        ip = get_client_ip()
        allowed, err_msg = check_ip_rate_limit(ip)
        if not allowed:
            if request.path.startswith('/api/'):
                return jsonify({"success": False, "message": err_msg}), 429
            return "429 Too Many Requests", 429

    # Authenticated user handling
    if is_authenticated():
        # If accessing disabled /login path when a custom secret path is active, return 404
        if request.path == '/login' and cur_login_path != '/login':
            return "404 Not Found", 404
        return None

    if has_explicit_cred:
        record_failed_attempt(get_client_ip())

    # Block unauthenticated API access immediately
    if request.path.startswith('/api/'):
        return jsonify({
            "success": False,
            "message": "未授权访问，请先通过管理密码登录",
            "need_login": True
        }), 401

    # Root path / handling:
    # Only redirect / to /login when login_path is default 'login' and stealth mode is OFF
    if request.path == '/' and cur_login_path == '/login' and not is_stealth_mode():
        return redirect('/login')

    # For ALL other unauthenticated paths (custom path active, stealth mode on, previous secret paths, scanner probes):
    # Strictly return 404! Never redirect to cur_login_path!
    return "404 Not Found", 404

@app.route('/login', methods=['GET'])
def login_route():
    cur_login_path = '/' + get_login_path()
    if cur_login_path != '/login':
        return "404 Not Found", 404
    if is_authenticated():
        return redirect('/')
    return render_template('login.html', is_configured=is_auth_configured(), login_path=get_login_path())

@app.route('/api/init_auth', methods=['POST'])
def api_init_auth():
    if is_auth_configured():
        return jsonify({"success": False, "message": "管理员密码已设定，无法重复初始化"}), 403

    data = request.get_json() or {}
    password = (data.get("password") or "").strip()
    if not password:
        return jsonify({"success": False, "message": "密码不能为空"}), 400
    if len(password) < 5:
        return jsonify({"success": False, "message": "为保障安全，密码长度不能少于 5 个字符"}), 400

    cfg = load_config()
    cfg.setdefault("global", {})["admin_password"] = password
    save_config(cfg)

    record_successful_attempt(get_client_ip())
    token = create_auth_token(password)
    resp = make_response(jsonify({"success": True, "message": "管理员密码初始化成功"}))
    resp.set_cookie('auth_session', token, max_age=86400 * 30, httponly=True, samesite='Lax')
    return resp

@app.route('/api/login', methods=['POST'])
def api_login():
    ip = get_client_ip()
    allowed, err_msg = check_ip_rate_limit(ip)
    if not allowed:
        return jsonify({"success": False, "message": err_msg}), 429

    if not is_auth_configured():
        return jsonify({"success": False, "message": "面板尚未初始化管理密码，请先完成安全初始化"}), 400

    data = request.get_json() or {}
    password = (data.get("password") or "").strip()
    remember = bool(data.get("remember", True))
    admin_pwd = get_admin_password()

    if hmac.compare_digest(password, admin_pwd):
        record_successful_attempt(ip)
        token = create_auth_token(admin_pwd)
        max_age = 86400 * 30 if remember else None
        resp = make_response(jsonify({"success": True, "message": "登录成功"}))
        resp.set_cookie('auth_session', token, max_age=max_age, httponly=True, samesite='Lax')
        return resp
    else:
        lock_sec = record_failed_attempt(ip)
        if lock_sec > 0:
            return jsonify({"success": False, "message": f"密码错误！连续失败次数过多，安全网关已锁定该 IP {lock_sec} 秒"}), 429
        return jsonify({"success": False, "message": "管理员密码错误，请重新输入"}), 400

@app.route('/api/auth/change_password', methods=['POST'])
def api_change_password():
    if not is_authenticated():
        return jsonify({"success": False, "message": "未登录"}), 401

    data = request.get_json() or {}
    old_pwd = (data.get("old_password") or "").strip()
    new_pwd = (data.get("new_password") or "").strip()
    admin_pwd = get_admin_password()

    if not hmac.compare_digest(old_pwd, admin_pwd):
        return jsonify({"success": False, "message": "当前原密码输入错误"}), 400
    if not new_pwd or len(new_pwd) < 5:
        return jsonify({"success": False, "message": "新密码长度不能少于 5 个字符"}), 400

    cfg = load_config()
    cfg.setdefault("global", {})["admin_password"] = new_pwd
    save_config(cfg)

    new_token = create_auth_token(new_pwd)
    resp = make_response(jsonify({"success": True, "message": "管理密码修改成功"}))
    resp.set_cookie('auth_session', new_token, max_age=86400 * 30, httponly=True, samesite='Lax')
    return resp

@app.route('/logout', methods=['GET'])
def logout_route():
    cur_login_path = '/' + get_login_path()
    resp = make_response(redirect(cur_login_path))
    resp.delete_cookie('auth_session')
    return resp

@app.after_request
def add_no_cache_headers(response):
    if request.path == '/' or request.path.endswith('.html') or request.path.startswith('/api/'):
        response.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate, max-age=0'
        response.headers['Pragma'] = 'no-cache'
        response.headers['Expires'] = '0'
    return response

# ------------------------------------------------------------------------------
# Routes: Web UI
# ------------------------------------------------------------------------------
@app.route('/')
def index():
    return render_template('index.html', js_version=int(time.time()))

# ------------------------------------------------------------------------------
# Routes: Config Management
# ------------------------------------------------------------------------------


# ------------------------------------------------------------------------------
# 自动三重检测（送中 / CN可达 / 成都三网）—— 纯内存缓存，每10分钟一轮
# 结果只存 AUTO_STATUS 内存字典，注入 /api/config 返回给面板展示，不写任何数据文件。
# ------------------------------------------------------------------------------
AUTO_STATUS = {}            # {server_id: {sz_status, cn_status, isp_status, updated_at}}
AUTO_STATUS_LOCK = threading.RLock()
AUTO_INTERVAL_SEC = 600     # 10分钟
AUTO_DAILY_SEC = 86400      # 24小时（送中+CN可达）

# 送中检测 probe 脚本（与手动检测同一份）
SZ_PROBE = 'echo IyEvdXNyL2Jpbi9lbnYgYmFzaAojIOmAgeS4reWPjOWHuuWPo+aOoua1i++8muacrOacuuWOn+eUnyArIFdBUlDvvIjlhoXmoLjnvZHljaEgLyBzaW5nLWJveCB3aXJlZ3VhcmQg5Ye656uZIC8g5Y6f55Sf5bey6LWwIFdBUlDvvIkKIyDovpPlh7o6CiMgICBOQVRJVkV8aXB8Z3xnbXxuYnx5CiMgICBXQVJQU1RBVEV8a2luZHxkZXRhaWwgICAgICAgICAga2luZDogbmF0aXZlX3dhcnAgfCBrZXJuZWxfb2sgfCBrZXJuZWxfb2ZmIHwgc2luZ2JveCB8IGFic2VudCB8IC4uLgojICAgV0FSUHxpcHxnfGdtfG5ifHkgICAgICAgICAgICAgIO+8iOiDveaOoua1i+WIsCBXQVJQIOWHuuWPo+aXtui+k+WHuu+8iQojICAgV0FSUElQfGlwCiMgICBOQVRJVkVXQVJQfG9ufG9mZgpleHBvcnQgUEFUSD0vdXNyL2xvY2FsL3NiaW46L3Vzci9sb2NhbC9iaW46L3Vzci9zYmluOi91c3IvYmluOi9zYmluOi9iaW4KClAoKXsKICBUPSIkMSI7IHNoaWZ0CiAgSVA9JCgiJEAiIC1tIDEwIGh0dHBzOi8vYXBpLmlwaWZ5Lm9yZyAyPi9kZXYvbnVsbCkKICBHPSQoIiRAIiAtbSAxMiAtbyAvZGV2L251bGwgLXcgJyV7cmVkaXJlY3RfdXJsfScgaHR0cHM6Ly93d3cuZ29vZ2xlLmNvbS8gMj4vZGV2L251bGwpCiAgR009JCgiJEAiIC1tIDEyIC1BICdNb3ppbGxhLzUuMCAoaVBob25lOyBDUFUgaVBob25lIE9TIDE4XzAgbGlrZSBNYWMgT1MgWCkgQXBwbGVXZWJLaXQvNjA1LjEuMTUnIC1vIC9kZXYvbnVsbCAtdyAnJXtyZWRpcmVjdF91cmx9JyBodHRwczovL3d3dy5nb29nbGUuY29tLyAyPi9kZXYvbnVsbCkKICBOQj0kKCIkQCIgLUwgLW0gMTUgLW8gL2Rldi9udWxsIC13ICcle3VybF9lZmZlY3RpdmV9JyBodHRwczovL25vdGVib29rbG0uZ29vZ2xlLmNvbS8gMj4vZGV2L251bGwpCiAgWT0kKCIkQCIgLUwgLW0gMTUgJ2h0dHBzOi8vd3d3LnlvdXR1YmUuY29tL3JlZD9obD1lbicgMj4vZGV2L251bGwgfCBncmVwIC1pbyAnbm90IGF2YWlsYWJsZSBpbiB5b3VyIGNvdW50cnknIHwgaGVhZCAtMSkKICBlY2hvICIke1R9fCR7SVB9fCR7R318JHtHTX18JHtOQn18JHtZfSIKfQoKIyDnlKggY2xvdWRmbGFyZSB0cmFjZSDliKTmlq3mn5DmnaHlh7rlj6PmmK/lkKbnnJ/nmoTnu4/ov4cgV0FSUO+8iOadg+WogeWIpOaNru+8jOavlOWvueavlCBJUCDlj6/pnaDvvIkKdHJhY2Vfd2FycCgpewogICIkQCIgLW0gMTAgaHR0cHM6Ly93d3cuY2xvdWRmbGFyZS5jb20vY2RuLWNnaS90cmFjZSAyPi9kZXYvbnVsbCB8IHNlZCAtbiAncy9ed2FycD0vL3AnIHwgaGVhZCAtMQp9CgpQIE5BVElWRSBjdXJsIC00IC1zCgpOQVRfV0FSUD0kKHRyYWNlX3dhcnAgY3VybCAtNCAtcykKZWNobyAiTkFUSVZFV0FSUHwke05BVF9XQVJQOi11bmtub3dufXwtIgoKIyAtLS0gMS4g5Y6f55Sf5Ye65Y+j5pys6Lqr5bey5ZyoIFdBUlAg5LiK77yI5bi46KeB5LqO5pW05py6IHdnY2Yg5YWo5bGA6Lev55Sx77yJLS0tCmlmIFsgIiROQVRfV0FSUCIgPSAib24iIF07IHRoZW4KICBlY2hvICJXQVJQU1RBVEV8bmF0aXZlX3dhcnB8bmF0aXZlLWVncmVzcy1pcy13YXJwIgogIGVjaG8gIldBUlBJUHwkKGN1cmwgLTQgLXMgLW0gOCBodHRwczovL2FwaS5pcGlmeS5vcmcgMj4vZGV2L251bGwpIgogIGV4aXQgMApmaQoKIyAtLS0gMi4g5YaF5qC4572R5Y2h77yId2ctcXVpY2sgLyB3Z2Nm77yJLS0tCldJRj0iIgpmb3IgYyBpbiB3YXJwIHdnY2Ygd2djZi13YXJwIHdhcnAtb3V0OyBkbwogIFsgLWUgIi9zeXMvY2xhc3MvbmV0LyRjIiBdICYmIHsgV0lGPSIkYyI7IGJyZWFrOyB9CmRvbmUKaWYgWyAteiAiJFdJRiIgXSAmJiBjb21tYW5kIC12IGlwID4vZGV2L251bGwgMj4mMTsgdGhlbgogIFdJRj0kKGlwIC1vIGxpbmsgMj4vZGV2L251bGwgfCBhd2sgLUYnOiAnICd7cHJpbnQgJDJ9JyB8IGdyZXAgLUUgJ14od2FycHx3Z2NmKScgfCBoZWFkIC0xKQpmaQoKaWYgWyAtbiAiJFdJRiIgXTsgdGhlbgogIFdfV0FSUD0kKHRyYWNlX3dhcnAgY3VybCAtNCAtcyAtLWludGVyZmFjZSAiJFdJRiIpCiAgaWYgWyAiJFdfV0FSUCIgPSAib24iIF07IHRoZW4KICAgIGVjaG8gIldBUlBTVEFURXxrZXJuZWxfb2t8JFdJRiIKICAgIFAgV0FSUCBjdXJsIC00IC1zIC0taW50ZXJmYWNlICIkV0lGIgogIGVsc2UKICAgICMg572R5Y2h5Zyo5L2G5Ye65Y+j5rKh6LWwIFdBUlDvvIjot6/nlLEv6KGo5pyq55Sf5pWI77yJCiAgICBlY2hvICJXQVJQU1RBVEV8a2VybmVsX29mZnwkV0lGLHdhcnA9JHtXX1dBUlA6LXVua25vd259IgogIGZpCiAgZXhpdCAwCmZpCgojIC0tLSAzLiBzaW5nLWJveCDlhoXnva4gd2lyZWd1YXJkIOWHuuermSAtLS0KU0JfQ0ZHPS9ldGMvc2luZy1ib3gvY29uZmlnLmpzb24KU0JfVEFHPSIiCmlmIFsgLWYgIiRTQl9DRkciIF0gJiYgY29tbWFuZCAtdiBweXRob24zID4vZGV2L251bGwgMj4mMTsgdGhlbgogIFNCX1RBRz0kKHB5dGhvbjMgLSAiJFNCX0NGRyIgPDwnUFknIDI+L2Rldi9udWxsCmltcG9ydCBqc29uLHN5cwp0cnk6CiAgICBjPWpzb24ubG9hZChvcGVuKHN5cy5hcmd2WzFdLGVuY29kaW5nPSJ1dGYtOCIpKQpleGNlcHQgRXhjZXB0aW9uOgogICAgc3lzLmV4aXQoMCkKZm9yIG8gaW4gYy5nZXQoIm91dGJvdW5kcyIsW10pOgogICAgdD1zdHIoby5nZXQoInRhZyIsIiIpKQogICAgaWYgdCBpbiAoIndhcnAtb3V0Iiwid2FycCIsIndhcnAtb3V0Ym91bmQiKSBhbmQgby5nZXQoInR5cGUiKSBpbiAoIndpcmVndWFyZCIsImRpcmVjdCIpOgogICAgICAgIHByaW50KHQpOyBicmVhawpQWQopCmZpCgppZiBbIC1uICIkU0JfVEFHIiBdICYmIGNvbW1hbmQgLXYgc2luZy1ib3ggPi9kZXYvbnVsbCAyPiYxOyB0aGVuCiAgV0lQPSQoc2luZy1ib3ggdG9vbHMgZmV0Y2ggLS1jb25maWcgIiRTQl9DRkciIC0tb3V0Ym91bmQgIiRTQl9UQUciIGh0dHBzOi8vYXBpLmlwaWZ5Lm9yZyAyPi9kZXYvbnVsbCB8IHRyIC1kICdcclxuJykKICBpZiBbIC1uICIkV0lQIiBdOyB0aGVuCiAgICBlY2hvICJXQVJQU1RBVEV8c2luZ2JveHwkU0JfVEFHIgogICAgZWNobyAiV0FSUElQfCRXSVAiCiAgICBHPSQoc2luZy1ib3ggdG9vbHMgZmV0Y2ggLS1jb25maWcgIiRTQl9DRkciIC0tb3V0Ym91bmQgIiRTQl9UQUciIGh0dHBzOi8vd3d3Lmdvb2dsZS5jb20vIDI+L2Rldi9udWxsIHwgZ3JlcCAtaW8gJ2dvb2dsZVwuY29tXC5oa1x8Z29vZ2xlXC5jblx8Y29uc2VudFwuZ29vZ2xlXC5jb21cfHNvcnJ5JyB8IGhlYWQgLTEpCiAgICBlY2hvICJXQVJQfCRXSVB8JEd8fHwiCiAgZWxzZQogICAgZWNobyAiV0FSUFNUQVRFfHNpbmdib3hfcHJvYmVfZmFpbGVkfCRTQl9UQUciCiAgZmkKZWxpZiBbIC1uICIkU0JfVEFHIiBdOyB0aGVuCiAgZWNobyAiV0FSUFNUQVRFfHNpbmdib3hfbm9fYmluYXJ5fCRTQl9UQUciCmVsc2UKICBlY2hvICJXQVJQU1RBVEV8YWJzZW50fC0iCmZpCg== | base64 -d | bash'


def _sz_judge(fields):
    ip_, g_, gm_, nb_, y_ = (list(fields) + [""] * 5)[:5]
    gs = bool(g_ and ("google.com.hk" in g_ or "google.cn" in g_ or "google.com.tw" in g_) and "hkredirect" in g_)
    gms = bool(gm_ and ("google.cn" in gm_ or "google.com.hk" in gm_))
    nbs = bool(nb_ and "location=unsupported" in nb_)
    ys = bool(y_ and "not available in your country" in y_.lower())
    detail = [{"name": "Google跳转", "sent": gs, "value": (g_ or "-")[:120]},
              {"name": "iPhone跳转", "sent": gms, "value": (gm_ or "-")[:120]},
              {"name": "NotebookLM", "sent": nbs, "value": (nb_ or "-")[:120]},
              {"name": "YouTube", "sent": ys, "value": "受限" if ys else "正常"}]
    hits = sum(1 for d in detail if d["sent"])
    if hits >= 2:
        verdict, level = "确认送中", "danger"
    elif hits == 1:
        verdict, level = "疑似送中", "warn"
    else:
        verdict, level = "未送中", "safe"
    return {"verdict": verdict, "level": level, "hits": hits, "total": 4,
            "exit_ip": ip_, "detail": detail}


def sendzhong_status_one(server):
    """返回送中sz_status(与手动检测同结构)，失败返回None"""
    runner = SSHRunner(server.get("host"), server.get("port", 22),
                       server.get("user") or "root", server.get("password", ""),
                       server.get("private_key", ""), timeout=12)
    try:
        runner.connect()
        code, out = runner.run_cmd(SZ_PROBE, timeout=150)
        runner.close()
        native_line = warp_line = ""
        warp_state = "absent"
        warp_ip = ""
        for ln in out.splitlines():
            ln = ln.strip()
            if ln.startswith("NATIVE|"):
                native_line = ln
            elif ln.startswith("WARP|"):
                warp_line = ln
            elif ln.startswith("WARPSTATE|"):
                parts = ln.split("|", 2)
                warp_state = parts[1] if len(parts) > 1 else "absent"
            elif ln.startswith("WARPIP|"):
                warp_ip = ln.split("|", 1)[1].strip()
        if not native_line:
            return None
        native = _sz_judge(native_line.split("|")[1:6])
        warp = _sz_judge(warp_line.split("|")[1:6]) if warp_line and any(warp_line.split("|")[1:6]) else None
        main = warp if warp else native
        # native_warp: 原生出口本身已在 WARP 上，无需再区分
        warp_broken = warp_state in ("singbox_probe_failed", "singbox_no_binary", "kernel_off")
        if warp:
            probe_mode = "split"
        elif warp_state == "native_warp":
            probe_mode = "native_warp"
        elif warp_state in ("singbox", "kernel_ok"):
            probe_mode = "warp_ip_only"
        else:
            probe_mode = "native"
        return {
            "verdict": main["verdict"], "level": main["level"], "hits": main["hits"], "total": 4,
            "exit_ip": main["exit_ip"], "probe_mode": probe_mode,
            "warp_state": warp_state, "warp_ip": warp_ip, "warp_broken": warp_broken,
            "google_url": "", "google_sent": False, "iphone_sent": False,
            "notebooklm_sent": False, "youtube_sent": False, "detail": main["detail"],
            "native": native, "warp": warp,
            "checked_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
    except Exception:
        try: runner.close()
        except Exception: pass
        return None


def _auto_update(sid, key, value):
    """逐字段更新内存状态（不同频率的线程互不覆盖）"""
    with AUTO_STATUS_LOCK:
        if sid not in AUTO_STATUS:
            AUTO_STATUS[sid] = {}
        AUTO_STATUS[sid][key] = value
        AUTO_STATUS[sid]["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")


def background_auto_isp():
    """后台守护：每10分钟对全部VPS跑【成都三网】检测，仅更新 isp_status（内存）"""
    time.sleep(20)  # 启动后错峰
    while True:
        try:
            servers = load_config().get("servers", [])
            if servers:
                from concurrent.futures import ThreadPoolExecutor as _TPE
                def one(srv):
                    try:
                        return str(srv.get("id")), isp_ping_server(srv)
                    except Exception:
                        return str(srv.get("id")), None
                with _TPE(max_workers=min(8, len(servers))) as ex:
                    for sid, res in ex.map(one, servers):
                        _auto_update(sid, "isp_status", res)
                print("[auto-isp] round done: " + str(len(servers)) + " servers @ " +
                      time.strftime("%H:%M:%S"), flush=True)
        except Exception as e:
            print("[auto-isp] error: " + str(e)[:120], flush=True)
        time.sleep(AUTO_INTERVAL_SEC)


def background_auto_daily():
    """后台守护：每24小时对全部VPS跑【送中 + CN可达】检测，仅更新 sz_status/cn_status（内存）"""
    time.sleep(90)  # 启动后错峰，避免与三网/巡检同时抢资源
    while True:
        try:
            cfg_now = load_config()
            servers = cfg_now.get("servers", [])
            if servers:
                from concurrent.futures import ThreadPoolExecutor as _TPE
                def one_sz(srv):
                    try:
                        return str(srv.get("id")), sendzhong_status_one(srv)
                    except Exception:
                        return str(srv.get("id")), None
                # 送中每台SSH耗时较长，并发适当低
                with _TPE(max_workers=min(5, len(servers))) as ex:
                    for sid, sz in ex.map(one_sz, servers):
                        if sz is not None:
                            _auto_update(sid, "sz_status", sz)
                # CN可达：优先走国内探针分片单SSH批量探测，未配探针机则走反向三网TCP+ICMP探测
                try:
                    cn_map = cn_probe_servers_smart(servers, cfg=cfg_now)
                    for sid, cn in cn_map.items():
                        if cn is not None:
                            _auto_update(str(sid), "cn_status", cn)
                except Exception as ce:
                    print("[auto-daily] cn probe error: " + str(ce)[:120], flush=True)
                print("[auto-daily] round done: " + str(len(servers)) + " servers @ " +
                      time.strftime("%H:%M:%S"), flush=True)
        except Exception as e:
            print("[auto-daily] error: " + str(e)[:120], flush=True)
        time.sleep(AUTO_DAILY_SEC)



threading.Thread(target=background_auto_isp, daemon=True).start()
threading.Thread(target=background_auto_daily, daemon=True).start()


@app.route('/api/auto_status', methods=['GET'])
def api_auto_status():
    """读取自动三重检测的内存状态（供面板展示，不读硬盘）"""
    with AUTO_STATUS_LOCK:
        return jsonify({"success": True, "status": dict(AUTO_STATUS),
                        "interval_sec": AUTO_INTERVAL_SEC, "daily_sec": AUTO_DAILY_SEC})


def _redact_uri_creds(uri):
    """把节点 URI 的凭据段替换为 ***，保留 scheme/host/port。"""
    u = str(uri or "")
    if "://" not in u:
        return u
    scheme, rest = u.split("://", 1)
    if scheme == "ss":
        if "@" in rest:
            return "ss://***@" + rest.split("@", 1)[1]
        return "ss://***"
    if "@" in rest:
        return scheme + "://***@" + rest.split("@", 1)[1]
    return u


def _redact_nodes_data(nd):
    if not isinstance(nd, dict):
        return nd
    out = {}
    for k, v in nd.items():
        if isinstance(v, list) and (k.endswith("nodes") or k in ("main_nodes", "argo_nodes")):
            out[k] = [_redact_uri_creds(x) for x in v]
        elif isinstance(v, dict):
            out[k] = _redact_nodes_data(v)
        else:
            out[k] = v
    return out


def sanitize_server_for_client(srv):
    s = json.loads(json.dumps(srv))
    for secret_fld in ("password", "private_key", "argo_token", "komari_token"):
        s[f"{secret_fld}_set"] = bool(s.get(secret_fld))
        s[secret_fld] = ""
    if "cached_nodes_data" in s:
        s["cached_nodes_data"] = _redact_nodes_data(s.get("cached_nodes_data"))
    return s


def sanitize_global_for_client(g):
    gc = json.loads(json.dumps(g or {}))
    for secret_fld in ("admin_password", "push_token", "cf_dns_token", "install_script_token", "cn_probe_password", "cn_probe_private_key"):
        gc[f"{secret_fld}_set"] = bool(gc.get(secret_fld))
        gc[secret_fld] = ""
    if isinstance(gc.get("komari"), dict):
        gc["komari"]["api_key_set"] = bool(gc["komari"].get("api_key"))
        gc["komari"]["api_key"] = ""
    return gc


@app.route('/api/config', methods=['GET'])
def get_config():
    cfg = load_config()
    cfg_copy = {
        "global": sanitize_global_for_client(cfg.get("global", {})),
        "servers": [sanitize_server_for_client(s) for s in cfg.get("servers", [])]
    }
    # 注入自动三重检测的内存状态（仅在内存状态时间戳比硬盘记录更新时采用）
    with AUTO_STATUS_LOCK:
        for srv in cfg_copy.get("servers", []):
            st = AUTO_STATUS.get(str(srv.get("id")))
            if st:
                if st.get("sz_status") is not None:
                    srv["sz_status"] = _pick_newer_status(srv.get("sz_status"), st["sz_status"])
                if st.get("cn_status") is not None:
                    srv["cn_status"] = _pick_newer_status(srv.get("cn_status"), st["cn_status"])
                if st.get("isp_status") is not None:
                    srv["isp_status"] = _pick_newer_status(srv.get("isp_status"), st["isp_status"])
    return jsonify(cfg_copy)

@app.route('/api/config/global', methods=['POST'])
def update_global_config():
    payload = request.get_json() or {}
    with config_lock:
        cfg = load_config()
        g = cfg.setdefault("global", {})
        # 敏感字段留空代表保持原值不变（除非显式传 clear_<field>=True）
        for secret_fld in ("admin_password", "push_token", "cf_dns_token", "install_script_token", "cn_probe_password", "cn_probe_private_key"):
            if secret_fld in payload:
                val = str(payload.get(secret_fld) or "")
                if secret_fld != "cn_probe_password":
                    val = val.strip()
                if payload.get(f"clear_{secret_fld}"):
                    g[secret_fld] = ""
                elif val:
                    g[secret_fld] = val
                payload.pop(secret_fld, None)
            payload.pop(f"clear_{secret_fld}", None)
        if "login_path" in payload:
            clean_lp = re.sub(r'[^a-zA-Z0-9_\-]', '', str(payload["login_path"])).strip().lstrip('/')
            payload["login_path"] = clean_lp if clean_lp else "login"
        if "stealth_mode" in payload:
            payload["stealth_mode"] = bool(payload["stealth_mode"])
        g.update(payload)
        save_config_unlocked(cfg)
        safe_g = sanitize_global_for_client(g)
    return jsonify({"success": True, "data": safe_g})

@app.route('/api/test_script_source', methods=['POST'])
def api_test_script_source():
    """测试面板本机从 GitHub 私有/公开仓库（或本地文件）拉取 sb-install-plus 脚本是否正常。"""
    data = request.get_json(silent=True) or {}
    cfg = load_config()
    g = cfg.get("global", {})
    url = (data.get("url") or g.get("install_script_url") or "").strip()
    token = (data.get("token") or "").strip()
    if not token and not data.get("clear_token"):
        token = (g.get("install_script_token") or "").strip()

    ok, content_or_err, meta = fetch_install_script_on_panel(
        g, force_refresh=True, override_url=url, override_token=token
    )
    if ok:
        kb = round(meta.get("size_bytes", 0) / 1024.0, 1)
        ver = f" | 版本: {meta['version']}" if meta.get("version") else ""
        return jsonify({
            "success": True,
            "message": f"脚本拉取校验成功！通道: {meta.get('source')} | 大小: {kb} KB ({meta.get('lines')} 行){ver}",
            "meta": meta,
        })
    return jsonify({"success": False, "message": f"拉取失败: {content_or_err}"}), 400


@app.route('/api/test_push_target', methods=['POST'])
def test_push_target():
    data = request.get_json() or {}
    url = (data.get('url') or '').strip().rstrip('/')
    token = (data.get('token') or '').strip()
    if not token:
        token = (load_config().get("global", {}).get("push_token") or "").strip()

    if not url:
        return jsonify({"success": False, "message": "面板 URL 不能为空"}), 400
    parsed_u = urllib.parse.urlparse(url)
    if parsed_u.scheme not in ('http', 'https') or not parsed_u.netloc:
        return jsonify({"success": False, "message": "面板 URL 必须为合法的 http:// 或 https:// 地址"}), 400

    if not REQUESTS_AVAILABLE:
        return jsonify({"success": True, "message": "requests 模块未安装，跳过预检"}), 200

    try:
        # Test connecting to cf-node-manager-plus API
        test_url = f"{url}/api/sources"
        headers = {'Authorization': f'Bearer {token}'} if token else {}
        resp = requests.get(test_url, headers=headers, timeout=6)
        if resp.status_code == 200:
            extra = ""
            try:
                jd = resp.json()
                if isinstance(jd, dict) and "sub_count" in jd:
                    extra = f" (订阅源 {jd.get('sub_count', 0)} 个 | 节点 {jd.get('node_count', 0)} 条 | 优选IP {jd.get('ip_count', 0)} 个)"
            except Exception:
                pass
            return jsonify({"success": True, "message": f"成功连通订阅管理面板！Token 鉴权通过{extra}"})
        elif resp.status_code == 401 or resp.status_code == 403:
            return jsonify({"success": False, "message": f"连通管理面板，但密码/Token 错误 (HTTP {resp.status_code})"})
        else:
            return jsonify({"success": True, "message": f"管理面板可达 (HTTP {resp.status_code})"})
    except Exception as e:
        return jsonify({"success": False, "message": f"无法连通目标管理面板: {str(e)}"})


@app.route('/api/ecosystem/sync', methods=['POST'])
def api_ecosystem_sync():
    """One-click ecosystem sync: sync Komari probe config & cluster health status to cf-node-manager-plus."""
    if not REQUESTS_AVAILABLE:
        return jsonify({"success": False, "message": "缺少 requests 模块，无法执行联动同步"}), 500
    cfg = load_config()
    g = cfg.get("global", {})
    push_url = (g.get("push_url") or "").strip().rstrip("/")
    push_token = (g.get("push_token") or "").strip()
    if not push_url:
        return jsonify({"success": False, "message": "请先在全局配置中填写订阅管理面板地址 (cf-node-manager-plus)"}), 400

    headers = {"Content-Type": "application/json"}
    if push_token:
        headers["Authorization"] = f"Bearer {push_token}"

    summary = {"probe_synced": False, "health_synced": False, "sources": None, "details": []}

    # 1. Sync Komari probe credentials & cluster panel URL
    kc = get_komari_config(cfg)
    cluster_url = (g.get("cluster_public_url") or "").strip().rstrip("/")
    if not cluster_url:
        try:
            cluster_url = request.host_url.rstrip("/")
        except Exception:
            cluster_url = ""
    if kc.get("url") and kc.get("api_key"):
        try:
            r1 = requests.post(
                f"{push_url}/api/ecosystem/sync_config",
                json={
                    "token": push_token,
                    "probe_type": "komari",
                    "probe_url": kc["url"],
                    "probe_token": kc["api_key"],
                    "cluster_panel_url": cluster_url,
                },
                headers=headers,
                timeout=10,
            )
            if r1.status_code == 200:
                summary["probe_synced"] = True
                summary["details"].append(f"Komari 探针配置已同步 ({kc['url']})")
            else:
                summary["details"].append(f"探针配置同步响应 HTTP {r1.status_code}")
        except Exception as e:
            summary["details"].append(f"探针配置同步异常: {e}")
    else:
        summary["details"].append("未配置 Komari API Key，跳过探针凭据同步")

    # 2. Sync cluster VPS health/CN-check/expiry state
    h_ok, h_res = sync_health_to_sub_panel(cfg, timeout=10)
    summary["health_synced"] = h_ok
    if h_ok:
        matched = h_res.get("matched", 0) if isinstance(h_res, dict) else 0
        summary["details"].append(f"集群健康状态已同步 (共 {len(cfg.get('servers', []))} 台 VPS，匹配更新 {matched} 个订阅源)")
    else:
        summary["details"].append(f"健康状态同步失败: {h_res}")

    # 3. Fetch live subscription overview from cf-node-manager-plus
    try:
        r3 = requests.get(f"{push_url}/api/sources", headers=headers, timeout=8)
        if r3.status_code == 200:
            summary["sources"] = r3.json()
    except Exception:
        pass

    return jsonify({
        "success": summary["probe_synced"] or summary["health_synced"],
        "message": " | ".join(summary["details"]),
        "data": summary,
    })


@app.route('/api/server/nodes/<server_id>', methods=['GET', 'POST'])
def api_server_nodes(server_id):
    """Fetch live node links & Mihomo YAML for a VPS, or trigger panel Relay Push to cf-node-manager-plus."""
    cfg = load_config()
    server = next((s for s in cfg.get("servers", []) if str(s.get("id")) == str(server_id)), None)
    if not server:
        return jsonify({"success": False, "message": "服务器不存在"}), 404

    if request.method == 'POST':
        body = request.get_json(silent=True) or {}
        action = (body.get("action") or "refresh").strip()
        if action == "relay_push":
            ok, msg, ndata = relay_push_server_nodes(server, cfg.get("global", {}))
            now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            with config_lock:
                cur = load_config()
                for s in cur.get("servers", []):
                    if str(s.get("id")) == str(server_id):
                        if ndata:
                            s["cached_nodes_data"] = ndata
                        s["last_push_at"] = now_str
                        s["last_push_status"] = "success" if ok else "error"
                        s["last_push_msg"] = msg
                        break
                save_config_unlocked(cur)
            return jsonify({"success": ok, "message": msg, "data": ndata})

    refresh = request.args.get("refresh") == "1" or request.method == 'POST'
    if not refresh and server.get("cached_nodes_data"):
        return jsonify({"success": True, "cached": True, "data": server["cached_nodes_data"]})

    res = fetch_server_nodes_via_ssh(server)
    if res.get("success"):
        with config_lock:
            cur = load_config()
            for s in cur.get("servers", []):
                if str(s.get("id")) == str(server_id):
                    s["cached_nodes_data"] = res["data"]
                    argo_info = res["data"].get("argo") or {}
                    if argo_info.get("domain") and s.get("argo_mode") == "quick":
                        s["argo_domain"] = argo_info["domain"]
                    break
            save_config_unlocked(cur)
        return jsonify({"success": True, "cached": False, "data": res["data"]})
    return jsonify({"success": False, "message": res.get("message", "拉取节点失败")}), 500


# ------------------------------------------------------------------------------
# 国内探活：支持「国内探针机正向探测（TCP代理端口+SSH端口+ICMP+UDP，兼容IPv4/IPv6/NAT）」
# 与「免探针机反向国内三网 TCP+ICMP 可达探测（未配置国内探针机时自动兜底）」双引擎
# ------------------------------------------------------------------------------
CN_PROBE_SCRIPT = r"""
import socket, subprocess, json, sys, time, re
from concurrent.futures import ThreadPoolExecutor

targets = json.load(open(sys.argv[1], encoding="utf-8"))


def clean_host(h):
    h = (h or "").strip()
    if h.startswith("[") and h.endswith("]"):
        h = h[1:-1]
    return h


def tcp_probe(ip, port, timeout=3.0):
    ch = clean_host(ip)
    st = time.time()
    s = None
    try:
        s = socket.create_connection((ch, int(port)), timeout=timeout)
        return True, round((time.time() - st) * 1000, 1), ""
    except Exception as e:
        return False, None, type(e).__name__
    finally:
        if s is not None:
            try:
                s.close()
            except Exception:
                pass


def ping_probe(ip):
    ch = clean_host(ip)
    if not ch:
        return None
    is_v6 = ":" in ch
    cmds = [["ping", "-6", "-c", "3", "-W", "2", ch], ["ping6", "-c", "3", "-W", "2", ch]] if is_v6 else [["ping", "-c", "3", "-W", "2", ch]]
    for cmd in cmds:
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
            m = re.search(r"=\s*[\d.]+/([\d.]+)/", p.stdout or "")
            if m:
                return round(float(m.group(1)), 1)
            times = [float(x) for x in re.findall(r"time[=<]([\d.]+)", p.stdout or "")]
            if times:
                return round(sum(times) / len(times), 1)
        except FileNotFoundError:
            continue
        except Exception:
            break
    return None


def udp_probe(ip, port, timeout=1.5):
    # 三态: True=有响应/端口明确开放; False=明确关闭; None=超时(可能开放也可能被过滤)
    ch = clean_host(ip)
    s = None
    try:
        infos = socket.getaddrinfo(ch, int(port), socket.AF_UNSPEC, socket.SOCK_DGRAM)
        if not infos:
            return False
        af, socktype, proto, _, sockaddr = infos[0]
        s = socket.socket(af, socktype, proto)
        s.settimeout(timeout)
        s.connect(sockaddr)
        s.send(b"\x00" * 64)
        try:
            s.recv(2048)
            return True
        except ConnectionRefusedError:
            return True
        except socket.timeout:
            return None
        except Exception:
            return None
    except Exception:
        return False
    finally:
        if s is not None:
            try:
                s.close()
            except Exception:
                pass


def uniq_ports(seq):
    res = []
    for p in (seq or []):
        try:
            pv = int(p)
        except Exception:
            continue
        if 0 < pv <= 65535 and pv not in res:
            res.append(pv)
    return res


def one(t):
    ip = t.get("host") or ""
    sid = str(t.get("id") or "")
    is_nat = bool(t.get("is_nat"))
    sb_running = bool(t.get("singbox_running"))
    proxy_tcp = uniq_ports(t.get("proxy_tcp_ports"))
    proxy_udp = uniq_ports(t.get("proxy_udp_ports"))
    port_pool = uniq_ports(t.get("port_pool"))
    ssh_ports = uniq_ports([t.get("ssh_port"), t.get("port")])
    # NAT 机没有独立公网入口，必须把整个映射端口池纳入候选
    if is_nat and port_pool:
        proxy_tcp = uniq_ports(proxy_tcp + port_pool)[:24]
    all_tcp = uniq_ports(proxy_tcp + ssh_ports)[:32]

    res = {
        "id": sid,
        "host": ip,
        "ports": all_tcp,
        "proxy_tcp_ports": proxy_tcp,
        "tcp_ok": False,
        "proxy_tcp_ok": False,
        "ssh_tcp_ok": False,
        "proxy_port_blocked": False,
        "tcp_port": None,
        "tcp_ms": None,
        "ping_ms": None,
        "udp_alive": False,
        "udp_maybe": False,
        "is_nat": is_nat,
        "err": "",
    }

    # 1. 优先探测实际代理 TCP 端口（Reality / AnyTLS / Snell 等）
    for p in proxy_tcp:
        ok, ms, err = tcp_probe(ip, p)
        if ok:
            res["tcp_ok"] = True
            res["proxy_tcp_ok"] = True
            res["tcp_port"] = p
            res["tcp_ms"] = ms
            break
        if not res["err"]:
            res["err"] = err

    # 2. 探测配置的 SSH 端口（NAT 机器绝不回退宿主机 22 端口，防止假阳性）
    for p in ssh_ports:
        if p in proxy_tcp and res["proxy_tcp_ok"]:
            break
        ok, ms, err = tcp_probe(ip, p)
        if ok:
            res["ssh_tcp_ok"] = True
            if not res["tcp_ok"]:
                res["tcp_ok"] = True
                res["tcp_port"] = p
                res["tcp_ms"] = ms
            break
        if not res["err"]:
            res["err"] = err

    # 3. ICMP Ping（NAT 共享 IP 的 Ping 仅反映宿主机是否被墙，不单独作为容器存活依据）
    res["ping_ms"] = ping_probe(ip)

    # 若 Sing-box 正在运行且存在代理 TCP 端口，但所有代理 TCP 端口均不通而 SSH/ICMP 能通，标记疑似代理端口被封
    if sb_running and proxy_tcp and (not res["proxy_tcp_ok"]) and (res["ssh_tcp_ok"] or res["ping_ms"] is not None):
        res["proxy_port_blocked"] = True
        if not res["err"]:
            res["err"] = "ProxyPortBlocked"

    # 4. UDP 辅助探测（优先代理 UDP 端口如 Hy2/TUIC，再尝试端口池/SSH 端口）
    udp_candidates = uniq_ports(proxy_udp + port_pool + all_tcp)
    if not res["tcp_ok"] and (res["ping_ms"] is None or is_nat) and udp_candidates:
        for up in udp_candidates[:6]:
            st = udp_probe(ip, up)
            if st is True:
                res["udp_alive"] = True
                break
            if st is None:
                res["udp_maybe"] = True

    return res


with ThreadPoolExecutor(max_workers=8) as ex:
    out = list(ex.map(one, targets))

print("CNPROBE_JSON:" + json.dumps(out, ensure_ascii=False))
"""

# 免探针机反向探测脚本：在目标海外 VPS 上对国内三网代表节点做 TCP(443/53/80) 握手 + ICMP 探测
REVERSE_CN_PROBE_SH = r"""#!/usr/bin/env bash
python3 - <<'PY' 2>/dev/null || python - <<'PY' 2>/dev/null
import socket, subprocess, time, json, re

TCP_TARGETS = [
    ("电信TCP", "220.181.38.148", 443),
    ("阿里云DNS", "223.5.5.5", 443),
    ("腾讯DNS", "119.29.29.29", 443),
    ("电信DNS", "61.139.2.69", 53),
    ("联通DNS", "119.6.6.6", 53),
]
PING_TARGETS = ["61.139.2.69", "119.6.6.6", "183.221.253.100"]

tcp_samples = []
last_err = ""
for _, h, p in TCP_TARGETS:
    s = None
    st = time.time()
    try:
        s = socket.create_connection((h, p), timeout=2.5)
        tcp_samples.append((p, round((time.time() - st) * 1000, 1)))
        if len(tcp_samples) >= 2:
            break
    except Exception as e:
        if not last_err:
            last_err = type(e).__name__
    finally:
        if s is not None:
            try: s.close()
            except Exception: pass

ping_samples = []
for h in PING_TARGETS:
    try:
        pr = subprocess.run(["ping", "-c", "1", "-W", "2", h], capture_output=True, text=True, timeout=4)
        m = re.search(r"time[=<]([\d.]+)", pr.stdout or "")
        if m:
            ping_samples.append(round(float(m.group(1)), 1))
    except Exception:
        pass

best_tcp = min(tcp_samples, key=lambda x: x[1]) if tcp_samples else (None, None)
best_ping = round(sum(ping_samples) / len(ping_samples), 1) if ping_samples else None
print("REV_CN_JSON:" + json.dumps({
    "tcp_ok": best_tcp[1] is not None,
    "tcp_port": best_tcp[0],
    "tcp_ms": best_tcp[1],
    "ping_ms": best_ping,
    "err": "" if (best_tcp[1] is not None or best_ping is not None) else (last_err or "Timeout"),
}))
PY
"""


def _port_range_ports(pr):
    """把 '10020-10039' / '10020,10021' 解析成端口列表（NAT 端口池），去重保序。"""
    out = []
    for seg in str(pr or "").replace("\uff0c", ",").split(","):
        seg = seg.strip()
        if not seg:
            continue
        if "-" in seg:
            try:
                a, b = seg.split("-", 1)
                a, b = int(a.strip()), int(b.strip())
                if 0 < a <= b <= 65535 and (b - a) <= 200:
                    out.extend(range(a, b + 1))
            except Exception:
                pass
        elif seg.isdigit():
            p = int(seg)
            if 0 < p <= 65535:
                out.append(p)
    seen = set()
    return [p for p in out if not (p in seen or seen.add(p))]


def _is_private_host(h):
    """私网/CGNAT/回环/链路本地一律视为「无独立公网入口」，正向探测不可作为可达依据。
    注意 100.64.0.0/10（CGNAT、Tailscale 常用段）在部分 Python 版本里 is_private 仍为 False，需显式判断。"""
    try:
        import ipaddress as _ip
        ip = _ip.ip_address(str(h or "").strip().strip("[]"))
        if ip.version == 4:
            if ip in _ip.ip_network("100.64.0.0/10"):
                return True
        return bool(ip.is_private or ip.is_loopback or ip.is_link_local
                    or ip.is_reserved or ip.is_unspecified)
    except Exception:
        return False


def _extract_server_probe_target(server, cfg=None):
    """提取单台 VPS 的真实代理端口（TCP/UDP）与 SSH 端口，杜绝 NAT 机回退 22 端口误判。"""
    ssh_port = int(server.get("port") or server.get("ssh_port") or 22)
    host = (server.get("host") or "").strip()
    port_pool = _port_range_ports(server.get("port_range"))
    is_nat = (server.get("port_mode") == "nat") or (ssh_port != 22 and bool(port_pool)) or _is_private_host(host)
    proxy_tcp = []
    proxy_udp = []

    ndata = server.get("cached_nodes_data")
    if isinstance(ndata, dict):
        for uri in (ndata.get("main_nodes") or []):
            u = str(uri or "").strip()
            if "://" not in u:
                continue
            scheme = u.split("://", 1)[0].lower()
            m = re.search(r"@(?:\[[^\]]+\]|[^:@/?#]+):(\d+)", u)
            if not m:
                m = re.search(r"://(?:\[[^\]]+\]|[^:@/?#]+):(\d+)", u)
            if m:
                p = int(m.group(1))
                if scheme in ("hysteria2", "hy2", "tuic"):
                    if p not in proxy_udp:
                        proxy_udp.append(p)
                else:
                    if p not in proxy_tcp:
                        proxy_tcp.append(p)
            pm = re.search(r"[?&](?:ports|mport)=([0-9,-]+)", u)
            if pm:
                for p in _port_range_ports(pm.group(1)):
                    if p not in proxy_udp:
                        proxy_udp.append(p)

    if not proxy_tcp and not proxy_udp and port_pool:
        if server.get("port_mode") == "nat":
            try:
                pi = calculate_ports(server, (cfg or {}).get("global", {}))
                for k in ("p_reality", "p_anytls", "p_snell"):
                    if pi.get(k) and int(pi[k]) > 0 and int(pi[k]) not in proxy_tcp:
                        proxy_tcp.append(int(pi[k]))
                for k in ("p_hy2", "p_tuic"):
                    if pi.get(k) and int(pi[k]) > 0 and int(pi[k]) not in proxy_udp:
                        proxy_udp.append(int(pi[k]))
            except Exception:
                pass
        # 兜底：NAT 端口池全量作为候选（映射端口通常 TCP/UDP 同号）
        for p in port_pool[:20]:
            if p not in proxy_tcp and p not in proxy_udp:
                proxy_tcp.append(p)

    lcr = server.get("last_check_result") or {}
    return {
        "id": str(server.get("id") or ""),
        "host": host,
        "port": ssh_port,
        "ssh_port": ssh_port,
        "proxy_tcp_ports": proxy_tcp,
        "proxy_udp_ports": proxy_udp,
        "port_pool": port_pool[:20],
        "is_nat": is_nat,
        "singbox_running": bool(lcr.get("singbox_running")),
    }


def _has_forward_cn_probe(cfg=None):
    if cfg is None:
        cfg = load_config()
    g = cfg.get("global", {})
    return bool(g.get("cn_probe_enabled") and (g.get("cn_probe_host") or "").strip())


def cn_probe_run(targets, override_probe_cfg=None):
    """通过国内探针机（或本机 local）正向批量探测 targets 列表；失败抛异常。"""
    cfg = load_config()
    g = dict(cfg.get("global", {}))
    if isinstance(override_probe_cfg, dict):
        g.update(override_probe_cfg)
    if override_probe_cfg is None and not g.get("cn_probe_enabled", False):
        raise Exception("国内探针未启用")
    host = (g.get("cn_probe_host") or "").strip()
    if not host:
        raise Exception("未配置国内探针主机")

    run_uid = uuid.uuid4().hex[:10]
    if host.lower() in ("127.0.0.1", "localhost", "::1", "local"):
        import tempfile
        tf_py = os.path.join(tempfile.gettempdir(), f"cnprobe_{run_uid}.py")
        tf_js = os.path.join(tempfile.gettempdir(), f"cnprobe_{run_uid}.json")
        try:
            with open(tf_py, "w", encoding="utf-8") as f:
                f.write(CN_PROBE_SCRIPT)
            with open(tf_js, "w", encoding="utf-8") as f:
                json.dump(targets, f, ensure_ascii=False)
            pr = subprocess.run([sys.executable, tf_py, tf_js], capture_output=True, text=True, timeout=90)
            out = (pr.stdout or "") + "\n" + (pr.stderr or "")
            line = next((l for l in out.splitlines() if "CNPROBE_JSON:" in l), None)
            if not line:
                raise Exception(f"本地探针未返回结果: {out[-160:]}")
            return json.loads(line.split("CNPROBE_JSON:", 1)[1])
        finally:
            for p in (tf_py, tf_js):
                try:
                    os.remove(p)
                except Exception:
                    pass

    import base64 as _b64
    payload = _b64.b64encode(json.dumps(targets, ensure_ascii=False).encode("utf-8")).decode("ascii")
    script_b64 = _b64.b64encode(CN_PROBE_SCRIPT.encode("utf-8")).decode("ascii")
    runner = SSHRunner(
        host,
        g.get("cn_probe_port", 22),
        g.get("cn_probe_user", "root"),
        g.get("cn_probe_password", ""),
        g.get("cn_probe_private_key", ""),
        timeout=12,
    )
    py_f = f"/tmp/cnprobe_{run_uid}.py"
    js_f = f"/tmp/cnprobe_{run_uid}.json"
    try:
        runner.connect()
        cmd = (
            f"echo {script_b64} | base64 -d > {py_f} && "
            f"echo {payload} | base64 -d > {js_f} && "
            f"(python3 {py_f} {js_f} 2>&1 || python {py_f} {js_f} 2>&1); "
            f"rm -f {py_f} {js_f}"
        )
        code, out = runner.run_cmd(cmd, timeout=90, pty=False)
        line = next((l for l in out.splitlines() if "CNPROBE_JSON:" in l), None)
        if not line:
            raise Exception(f"国内探针机未返回有效结果 (请确认探针机已安装 python3): {out.strip()[-180:]}")
        return json.loads(line.split("CNPROBE_JSON:", 1)[1])
    finally:
        runner.close()


def _cn_record(r, probe_mode="forward"):
    """把探测原始结果整理为标准面板记录。"""
    ping_ms = r.get("ping_ms")
    tcp_ok = bool(r.get("tcp_ok"))
    udp_alive = bool(r.get("udp_alive"))
    is_nat = bool(r.get("is_nat"))
    proxy_blocked = bool(r.get("proxy_port_blocked"))

    udp_maybe = bool(r.get("udp_maybe"))
    if is_nat and probe_mode == "forward":
        # NAT 共享 IP 主机：宿主机 ICMP 通不代表容器端口可达，必须以分配的 TCP/UDP 端口为准
        reachable = bool(tcp_ok or udp_alive)
        err = r.get("err", "")
        if not reachable and udp_maybe:
            # UDP 端口超时：NAT 映射端口通常确实开放，但 QUIC 不回垃圾包，无法确证
            reachable = True
            err = "UDP端口超时(可能开放，无法确证)"
        if not reachable and ping_ms is not None and not err:
            err = "NAT端口不通(宿主机ICMP通)"
    else:
        reachable = bool(tcp_ok or ping_ms is not None or udp_alive)
        err = r.get("err", "")

    if probe_mode == "reverse":
        method = "reverse_tcp" if tcp_ok else ("reverse_icmp" if ping_ms is not None else "none")
    else:
        if tcp_ok:
            method = "tcp"
        elif ping_ms is not None and not is_nat:
            method = "icmp"
        elif udp_alive:
            method = "udp"
        elif udp_maybe:
            method = "udp_maybe"
        else:
            method = "none"

    return {
        "reachable": reachable,
        "probe_mode": probe_mode,
        "method": method,
        "tcp_ok": tcp_ok,
        "proxy_tcp_ok": bool(r.get("proxy_tcp_ok")),
        "proxy_port_blocked": proxy_blocked,
        "tcp_ms": r.get("tcp_ms"),
        "tcp_port": r.get("tcp_port"),
        "ping_ms": ping_ms,
        "udp_alive": udp_alive,
        "udp_maybe": udp_maybe,
        "ports_tried": r.get("ports") or [],
        "err": err,
        "checked_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }


def cn_reverse_probe_one(server, cfg=None):
    """免国内探针机模式：SSH 登录目标 VPS 反向探测国内三网 TCP(443/53) + ICMP 连通性。"""
    if cfg is None:
        cfg = load_config()
    g = cfg.get("global", {})
    import base64 as _b64
    sh_b64 = _b64.b64encode(REVERSE_CN_PROBE_SH.encode("utf-8")).decode("ascii")
    runner = SSHRunner(
        server.get("host"),
        server.get("port", 22),
        server.get("user") or g.get("default_ssh_user", "root"),
        server.get("password", ""),
        server.get("private_key", ""),
        timeout=12,
    )
    try:
        runner.connect()
        code, out = runner.run_cmd(f"echo {sh_b64} | base64 -d | bash", timeout=35, pty=False)
        line = next((l for l in out.splitlines() if "REV_CN_JSON:" in l), None)
        if line:
            raw = json.loads(line.split("REV_CN_JSON:", 1)[1])
            return _cn_record(raw, probe_mode="reverse")
        # 若远端无 python，降级用内置 ISP_PING_SH 结果推导
        isp_res = isp_ping_server(server)
        ok_ms = [d["ms"] for d in isp_res.values() if isinstance(d, dict) and d.get("ok") and d.get("ms") is not None]
        avg_ping = round(sum(ok_ms) / len(ok_ms), 1) if ok_ms else None
        return _cn_record({"tcp_ok": False, "ping_ms": avg_ping, "err": "" if avg_ping is not None else "AllISPTimeout"}, probe_mode="reverse")
    except Exception as e:
        return {
            "reachable": False,
            "probe_mode": "reverse",
            "method": "none",
            "tcp_ok": False,
            "proxy_tcp_ok": False,
            "proxy_port_blocked": False,
            "tcp_ms": None,
            "tcp_port": None,
            "ping_ms": None,
            "udp_alive": False,
            "ports_tried": [],
            "err": f"VPS SSH不可达: {str(e)[:80]}",
            "checked_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
    finally:
        runner.close()


def cn_probe_one(server, cfg=None):
    if cfg is None:
        cfg = load_config()
    if _has_forward_cn_probe(cfg):
        t = _extract_server_probe_target(server, cfg=cfg)
        r = cn_probe_run([t])[0]
        return _cn_record(r, probe_mode="forward")
    return cn_reverse_probe_one(server, cfg=cfg)


def cn_probe_servers_smart(servers, cfg=None):
    """对多台 VPS 执行智能国内探活，返回 {server_id: cn_record}。"""
    if cfg is None:
        cfg = load_config()
    results = {}
    if not servers:
        return results
    if _has_forward_cn_probe(cfg):
        chunk_size = 15
        for start in range(0, len(servers), chunk_size):
            batch = servers[start:start + chunk_size]
            targets = [_extract_server_probe_target(s, cfg=cfg) for s in batch]
            batch_res = cn_probe_run(targets)
            by_id = {str(r.get("id") or ""): r for r in batch_res}
            for idx, srv in enumerate(batch):
                sid = str(srv.get("id") or "")
                r = by_id.get(sid) or (batch_res[idx] if idx < len(batch_res) else None)
                if r:
                    results[sid] = _cn_record(r, probe_mode="forward")
        _annotate_reverse_for_unreachable(servers, results, cfg=cfg)
        return results

    from concurrent.futures import ThreadPoolExecutor as _TPE
    def _one(srv):
        return str(srv.get("id") or ""), cn_reverse_probe_one(srv, cfg=cfg)
    with _TPE(max_workers=min(8, len(servers))) as ex:
        for sid, rec in ex.map(_one, servers):
            results[sid] = rec
    return results


def _annotate_reverse_for_unreachable(servers, results, cfg=None):
    """正向探测判不可达的机器，补一次反向探测，仅用于区分「主机在线但入站不通」与「整机失联」。
    反向结果不覆盖 reachable（方向相反，不能作为入站可达依据），只写入 reverse_check 供 UI 展示。"""
    from concurrent.futures import ThreadPoolExecutor as _TPE
    pending = []
    for srv in servers:
        sid = str(srv.get("id") or "")
        rec = results.get(sid) or {}
        if rec and not rec.get("reachable"):
            pending.append(srv)
    if not pending:
        return
    def _one(srv):
        try:
            return str(srv.get("id") or ""), cn_reverse_probe_one(srv, cfg=cfg)
        except Exception:
            return str(srv.get("id") or ""), None
    with _TPE(max_workers=min(8, len(pending))) as ex:
        for sid, rev in ex.map(_one, pending):
            rec = results.get(sid)
            if rec is None:
                continue
            rec["reverse_check"] = {
                "reachable": bool(rev and rev.get("reachable")),
                "method": (rev or {}).get("method"),
                "tcp_ms": (rev or {}).get("tcp_ms"),
                "ping_ms": (rev or {}).get("ping_ms"),
                "err": (rev or {}).get("err", ""),
            }


@app.route('/api/test_cn_probe', methods=['POST'])
def api_test_cn_probe():
    """测试国内探活中转机的 SSH 连通性与 Python3 探测环境。"""
    data = request.get_json(silent=True) or {}
    cfg = load_config()
    g = cfg.get("global", {})
    host = (data.get("host") or g.get("cn_probe_host") or "").strip()
    if not host:
        return jsonify({"success": False, "message": "请先填写国内探针机 IP 或域名（若本面板就在国内，可填 127.0.0.1）"}), 400
    port = int(data.get("port") or g.get("cn_probe_port") or 22)
    user = (data.get("user") or g.get("cn_probe_user") or "root").strip() or "root"
    pwd = data.get("password") if data.get("password") else g.get("cn_probe_password", "")
    pkey = data.get("private_key") if data.get("private_key") else g.get("cn_probe_private_key", "")
    override = {
        "cn_probe_enabled": True,
        "cn_probe_host": host,
        "cn_probe_port": port,
        "cn_probe_user": user,
        "cn_probe_password": pwd,
        "cn_probe_private_key": pkey,
    }
    try:
        st = time.time()
        res = cn_probe_run([{
            "id": "self_test",
            "host": "223.5.5.5",
            "port": 443,
            "ssh_port": 443,
            "proxy_tcp_ports": [443],
            "proxy_udp_ports": [],
            "is_nat": False,
            "singbox_running": False,
        }], override_probe_cfg=override)
        cost_ms = int((time.time() - st) * 1000)
        r0 = res[0] if res else {}
        return jsonify({
            "success": True,
            "message": f"国内探针机连通正常！探针→阿里云DNS:443 TCP={r0.get('tcp_ms') or '-'}ms (总耗时 {cost_ms}ms)",
        })
    except Exception as e:
        return jsonify({"success": False, "message": f"国内探针测试失败: {e}"}), 400


# ------------------------------------------------------------------------------
# VPS → 国内三网延迟探测（成都节点）
# 原理：在每台 VPS 上 ping 成都电信/联通/移动三个固定 IP，取平均延迟与丢包率。
# 目标 IP 可在 global.isp_targets 配置；未配置用默认值。
# ------------------------------------------------------------------------------
ISP_TARGETS_DEFAULT = {
    "电信": "61.139.2.69",      # 成都电信 DNS, AS4134
    "联通": "119.6.6.6",        # 成都联通 DNS, AS4837
    "移动": "183.221.253.100",  # 成都移动 DNS, AS9808
}

ISP_PING_SH = r'''#!/bin/bash
# 在目标VPS上执行: 对每个成都运营商IP ping 20次,输出每次通断+延迟,供面板画绿红分段进度条
# 输出: ISP_RESULT|运营商|平均延迟|丢包率|逐次结果(1:ms,0:- ...)
items="$1"
for item in $items; do
  isp="${item%%:*}"
  ip="${item##*:}"
  seq=""
  sum=0
  cnt=0
  raw=$(ping -c 20 -i 0.2 -W 1 "$ip" 2>/dev/null)
  map=$(echo "$raw" | awk '/time=/ { if (match($0,/(icmp_seq|seq)=[0-9]+/)) { s=substr($0,RSTART,RLENGTH); sub(/^[^=]*=/,"",s); if (match($0,/time=[0-9.]+/)) { t=substr($0,RSTART+5,RLENGTH-5); print s" "t } } }')
  base=$(echo "$map" | head -1 | cut -d" " -f1)
  if [ -z "$base" ]; then base=1; fi
  for i in $(seq "$base" $((base+19))); do
    t=$(echo "$map" | awk -v k="$i" '$1==k{print $2; exit}')
    if [ -n "$t" ]; then
      seq="${seq}1:$t,"
      sum=$(awk "BEGIN{print $sum+$t}")
      cnt=$((cnt+1))
    else
      seq="${seq}0:-,"
    fi
  done
  loss=$(( (20-cnt)*100/20 ))
  if [ "$cnt" -gt 0 ]; then
    avg=$(awk "BEGIN{printf \"%.3f\", $sum/$cnt}")
  else
    avg=""
  fi
  seq="${seq%,}"
  echo "ISP_RESULT|${isp}|${avg:-timeout}|${loss}|${seq}"
done
'''


def _isp_targets(cfg):
    g = cfg.get("global", {})
    t = g.get("isp_targets")
    if isinstance(t, dict) and t:
        return t
    return ISP_TARGETS_DEFAULT


def isp_ping_server(server):
    """SSH到VPS执行成都三网ping,返回 {电信:{ms,loss,ok},联通:{...},移动:{...}}"""
    cfg = load_config()
    g = cfg.get("global", {})
    targets = _isp_targets(cfg)
    items = " ".join(isp + ":" + ip for isp, ip in targets.items())
    import base64 as _b64
    script_b64 = _b64.b64encode(ISP_PING_SH.encode()).decode()
    items_b64 = _b64.b64encode(items.encode()).decode()
    runner = SSHRunner(server.get("host"), server.get("port", 22),
                       server.get("user") or g.get("default_ssh_user", "root"),
                       server.get("password", ""), server.get("private_key", ""), timeout=15)
    result = {}
    try:
        runner.connect()
        cmd = ("echo " + script_b64 + " | base64 -d > /tmp/isp_ping.sh && chmod +x /tmp/isp_ping.sh && "
               "bash /tmp/isp_ping.sh \"$(echo " + items_b64 + " | base64 -d)\"")
        code, out = runner.run_cmd(cmd, timeout=60)
        for line in out.splitlines():
            if not line.startswith("ISP_RESULT|"):
                continue
            parts = line.split("|")
            if len(parts) < 4:
                continue
            isp, ms, loss = parts[1], parts[2], parts[3]
            try:
                ms_val = float(ms) if ms != "timeout" else None
            except ValueError:
                ms_val = None
            try:
                loss_val = int(loss)
            except ValueError:
                loss_val = 100
            seq_str = parts[4] if len(parts) > 4 else ""
            # 解析逐次结果 "1:250,0:-,1:255" -> [{ok,ms}...]
            probes = []
            for seg in seq_str.split(","):
                if not seg or ":" not in seg:
                    continue
                flag, val = seg.split(":", 1)
                try:
                    pms = float(val) if flag == "1" and val not in ("-", "") else None
                except ValueError:
                    pms = None
                probes.append({"ok": flag == "1" and pms is not None, "ms": pms})
            # 状态只看是否有平均延迟: 三次全丢则无avg->超时; 有任意一次通就有avg->正常(用平均值)
            result[isp] = {
                "ms": ms_val, "loss": loss_val,
                "ok": ms_val is not None,
                "probes": probes,
                "ip": targets.get(isp, ""),
                "checked_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            }
        # 三网全部不可达时补测通用国内地址：能通说明只是 ICMP 被限，不是节点挂了
        if result and all(v.get("ok") is not True for v in result.values()):
            try:
                _c, _fb = runner.run_cmd(
                    "ping -c 4 -W 1 223.5.5.5 2>/dev/null || ping -c 4 -W 1 114.114.114.114 2>/dev/null",
                    timeout=20)
                _m = re.search(r"min/avg/max[^=]*=\s*([\d.]+)/([\d.]+)/", _fb or "")
                _fb_ms = float(_m.group(2)) if _m else None
                if _fb_ms is None:
                    _m2 = re.search(r"(\d+) packets transmitted, (\d+) (?:packets )?received", _fb or "")
                    if _m2 and int(_m2.group(2)) > 0:
                        _fb_ms = 0.0
                if _fb_ms is not None:
                    for _v in result.values():
                        _v["icmp_limited"] = True
                        _v["fallback_ms"] = _fb_ms
            except Exception:
                pass
    except Exception as e:
        for isp in targets:
            result[isp] = {"ms": None, "loss": 100, "ok": False,
                           "ip": targets.get(isp, ""), "err": str(e)[:120],
                           "checked_at": time.strftime("%Y-%m-%d %H:%M:%S")}
    finally:
        runner.close()
    # 保证三个运营商都有条目
    for isp in ISP_TARGETS_DEFAULT:
        if isp not in result:
            result[isp] = {"ms": None, "loss": 100, "ok": False,
                           "ip": targets.get(isp, ""),
                           "checked_at": time.strftime("%Y-%m-%d %H:%M:%S")}
    return result


@app.route('/api/isp_config', methods=['GET', 'POST'])
def isp_config():
    """读取/保存三网探测目标IP"""
    if request.method == 'GET':
        g = load_config().get("global", {})
        return jsonify({"success": True, "isp_targets": _isp_targets(load_config())})
    data = request.get_json(silent=True) or {}
    with config_lock:
        cur = load_config()
        cur.setdefault("global", {})["isp_targets"] = data.get("isp_targets", ISP_TARGETS_DEFAULT)
        save_config_unlocked(cur)
    return jsonify({"success": True})


@app.route('/api/isp_ping/<server_id>', methods=['POST'])
def isp_ping_single(server_id):
    """对单机发起三网延迟探测（异步任务）"""
    cfg = load_config()
    server = next((s for s in cfg.get("servers", []) if str(s.get("id")) == str(server_id)), None)
    if not server:
        return jsonify({"success": False, "message": "服务器不存在"}), 404
    sname = server.get("name") or server.get("host")
    task_id = create_task("isp_ping", server_id, "三网延迟探测: " + str(sname))
    append_task_log(task_id, "从 [" + str(sname) + "] ping 成都电信/联通/移动...", step="发起探测", progress=20)

    def worker():
        try:
            r = isp_ping_server(server)
            with config_lock:
                cur = load_config()
                for x in cur.get("servers", []):
                    if str(x.get("id")) == str(server_id):
                        x["isp_status"] = r
                        break
                save_config_unlocked(cur)
            _auto_update(str(server_id), "isp_status", r)
            parts = []
            for isp, d in r.items():
                ms = d.get("ms")
                parts.append(isp + " " + (str(ms) + "ms" if ms is not None else "超时") +
                             " 丢包" + str(d.get("loss")) + "%")
            append_task_log(task_id, "三网探测完成：" + " / ".join(parts), step="完成", progress=100)
            finish_task(task_id, success=True)
        except Exception as e:
            append_task_log(task_id, "[ERR] 三网探测失败: " + str(e), step="异常", progress=100)
            finish_task(task_id, success=False, error=str(e))

    threading.Thread(target=worker, daemon=True).start()
    return jsonify({"success": True, "task_id": task_id})


@app.route('/api/isp_ping_all', methods=['POST'])
def isp_ping_all():
    """批量三网延迟探测"""
    data = request.get_json(silent=True) or {}
    req_sids = [str(x) for x in (data.get("server_ids") or [])]
    servers = load_config().get("servers", [])
    if req_sids:
        servers = [s for s in servers if str(s.get("id")) in req_sids]
    if not servers:
        return jsonify({"success": False, "message": "当前没有选定任何 VPS"}), 400
    task_id = create_task("isp_ping_all", "", "三网延迟探测: " + str(len(servers)) + "台")
    append_task_log(task_id, "开始批量三网探测（" + str(len(servers)) + "台）...", step="发起探测", progress=5)

    def worker():
        from concurrent.futures import ThreadPoolExecutor as _TPE
        done = [0]
        def one(srv):
            try:
                r = isp_ping_server(srv)
                with config_lock:
                    cur = load_config()
                    for x in cur.get("servers", []):
                        if str(x.get("id")) == str(srv.get("id")):
                            x["isp_status"] = r
                            break
                    save_config_unlocked(cur)
                _auto_update(str(srv.get("id")), "isp_status", r)
                name = srv.get("name") or srv.get("host")
                append_task_log(task_id, "[" + str(name) + "] " +
                                " / ".join(isp + ":" + (str(d.get("ms")) + "ms" if d.get("ms") is not None else "超时")
                                           for isp, d in r.items()))
            except Exception as e:
                append_task_log(task_id, "[" + str(srv.get("name")) + "] 失败 " + str(e))
            finally:
                done[0] += 1
        with _TPE(max_workers=min(8, len(servers))) as ex:
            list(ex.map(one, servers))
        finish_task(task_id, success=True)

    threading.Thread(target=worker, daemon=True).start()
    return jsonify({"success": True, "task_id": task_id})

# ------------------------------------------------------------------------------
# Routes: Server Management
# ------------------------------------------------------------------------------
@app.route('/api/server/add', methods=['POST'])
def add_server():
    data = request.get_json() or {}
    host = (data.get('host') or '').strip()
    if not host:
        return jsonify({"success": False, "message": "VPS IP 或域名不能为空"}), 400

    server_id = str(uuid.uuid4())
    srv_name = (data.get('name') or host).strip()
    tag_main = (data.get('tag_main') or '').strip()
    if not tag_main or tag_main == srv_name or tag_main == host:
        tag_main = f"{srv_name}本机"

    tag_argo = (data.get('tag_argo') or '').strip()
    if not tag_argo or tag_argo.endswith("-Argo") or tag_argo == srv_name or tag_argo == host:
        tag_argo = f"{srv_name}优选"

    with config_lock:
        cfg = load_config()
        g_cfg = cfg.get("global", {})
        argo_trans = (data.get('argo_transport') or g_cfg.get('default_argo_transport') or 'xhttp').strip().lower()
        if argo_trans not in ('xhttp', 'both', 'ws'):
            argo_trans = 'xhttp'
        argo_xmode = (data.get('argo_xhttp_mode') or g_cfg.get('default_argo_xhttp_mode') or 'stream-up').strip().lower()
        if argo_xmode not in ('stream-up', 'auto', 'packet-up', 'stream-one'):
            argo_xmode = 'stream-up'
        argo_xalpn = (data.get('argo_xhttp_alpn') or g_cfg.get('default_argo_xhttp_alpn') or 'h3').strip() or 'h3'

        server = {
            "id": server_id,
            "name": srv_name,
            "host": host,
            "port": int(data.get('port') or 22),
            "user": (data.get('user') or 'root').strip(),
            "auth_type": data.get('auth_type', 'password'),
            "password": data.get('password', ''),
            "private_key": data.get('private_key', ''),
            "tag_main": tag_main,
            "tag_argo": tag_argo,
            "port_mode": data.get('port_mode', 'auto'),
            "port_range": data.get('port_range', '').strip(),
            "domain": data.get('domain', '').strip(),
            "reality_sni": data.get('reality_sni', '').strip(),
            "argo_enabled": bool(data.get('argo_enabled', False)),
            "argo_mode": (data.get('argo_mode') or 'fixed').strip(),
            "argo_protocol": (data.get('argo_protocol') or 'http2').strip(),
            "argo_domain": data.get('argo_domain', '').strip(),
            "argo_transport": argo_trans,
            "argo_xhttp_mode": argo_xmode,
            "argo_xhttp_alpn": argo_xalpn,
            "argo_token": clean_argo_token(data.get('argo_token', '')),
            "warp_mode": (data.get('warp_mode') or '').strip(),
            "snell_mode": (data.get('snell_mode') or '').strip(),
            "status": "idle",
            "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        }

        cfg["servers"].append(server)
        save_config_unlocked(cfg)
        safe_srv = sanitize_server_for_client(server)
    return jsonify({"success": True, "data": safe_srv})

@app.route('/api/server/update/<server_id>', methods=['POST'])
def update_server(server_id):
    data = request.get_json() or {}
    with config_lock:
        cfg = load_config()
        server = next((s for s in cfg.get("servers", []) if str(s.get("id")) == str(server_id)), None)
        if not server:
            return jsonify({"success": False, "message": "服务器不存在"}), 404

        updatable_fields = [
            'name', 'host', 'port', 'user', 'auth_type', 'password', 'private_key',
            'tag_main', 'tag_argo', 'port_mode', 'port_range', 'domain', 'reality_sni',
            'argo_enabled', 'argo_mode', 'argo_protocol', 'argo_domain', 'argo_transport',
            'argo_xhttp_mode', 'argo_xhttp_alpn', 'argo_token',
            'warp_mode', 'snell_mode'
        ]
        for field in updatable_fields:
            if field in data:
                if field in ('password', 'private_key', 'argo_token'):
                    raw_val = data[field]
                    cleaned = clean_argo_token(raw_val) if field == 'argo_token' else str(raw_val or '')
                    if data.get(f'clear_{field}'):
                        server[field] = ''
                    elif cleaned:
                        server[field] = cleaned
                elif field == 'port':
                    server[field] = int(data[field] or 22)
                elif field == 'argo_enabled':
                    server[field] = bool(data[field])
                elif field == 'argo_transport':
                    at = str(data[field] or 'xhttp').strip().lower()
                    server['argo_transport'] = at if at in ('xhttp', 'both', 'ws') else 'xhttp'
                elif field == 'argo_xhttp_mode':
                    xm = str(data[field] or 'stream-up').strip().lower()
                    server['argo_xhttp_mode'] = xm if xm in ('stream-up', 'auto', 'packet-up', 'stream-one') else 'stream-up'
                elif field == 'argo_xhttp_alpn':
                    server['argo_xhttp_alpn'] = str(data[field] or 'h3').strip() or 'h3'
                elif field == 'name':
                    server['name'] = str(data['name']).strip() or server.get('host', '')
                elif field == 'tag_main':
                    val = str(data['tag_main']).strip()
                    s_name = server.get('name', server.get('host'))
                    if not val or val == s_name:
                        val = f"{s_name}本机"
                    server['tag_main'] = val
                elif field == 'tag_argo':
                    val = str(data['tag_argo']).strip()
                    s_name = server.get('name', server.get('host'))
                    if not val or val.endswith('-Argo') or val == s_name:
                        val = f"{s_name}优选"
                    server['tag_argo'] = val
                else:
                    server[field] = data[field]

        s_name = server.get('name', server.get('host'))
        if not server.get('tag_main') or server.get('tag_main') == s_name:
            server['tag_main'] = f"{s_name}本机"
        if not server.get('tag_argo') or server.get('tag_argo', '').endswith('-Argo') or server.get('tag_argo') == s_name:
            server['tag_argo'] = f"{s_name}优选"

        save_config_unlocked(cfg)
        safe_srv = sanitize_server_for_client(server)
    return jsonify({"success": True, "data": safe_srv})

@app.route('/api/server/delete/<server_id>', methods=['POST'])
def delete_server(server_id):
    with config_lock:
        cfg = load_config()
        orig_len = len(cfg.get("servers", []))
        cfg["servers"] = [s for s in cfg.get("servers", []) if str(s.get("id")) != str(server_id)]
        if len(cfg["servers"]) == orig_len:
            return jsonify({"success": False, "message": "未找到要删除的服务器"}), 404
        save_config_unlocked(cfg)
    with AUTO_STATUS_LOCK:
        AUTO_STATUS.pop(str(server_id), None)
    return jsonify({"success": True})

@app.route('/api/server/batch_delete', methods=['POST'])
def batch_delete_servers():
    data = request.get_json() or {}
    sids = [str(x) for x in (data.get('server_ids') or [])]
    if not sids:
        return jsonify({"success": False, "message": "未选定任何 VPS"}), 400
    with config_lock:
        cur = load_config()
        original_count = len(cur.get("servers", []))
        cur["servers"] = [s for s in cur.get("servers", []) if str(s.get("id")) not in sids]
        deleted_count = original_count - len(cur["servers"])
        save_config_unlocked(cur)
    return jsonify({"success": True, "message": f"已成功从集群管理面板移除 {deleted_count} 台 VPS", "count": deleted_count})

@app.route('/api/server/sync_client_backup', methods=['POST'])
def sync_client_backup():
    """Restores servers from client browser localStorage backup."""
    data = request.get_json() or {}
    client_servers = data.get("servers", [])
    if not isinstance(client_servers, list) or not client_servers:
        return jsonify({"success": False, "message": "备份数据为空或格式不正确"}), 400

    with config_lock:
        cfg = load_config()
        existing_keys = {(s.get("host"), int(s.get("port", 22))) for s in cfg.get("servers", [])}
        restored_count = 0

        for s in client_servers:
            if not s.get("host"):
                continue
            key = (s.get("host"), int(s.get("port", 22)))
            if key not in existing_keys:
                name = s.get("name") or s.get("host")
                if not s.get("tag_main") or s.get("tag_main") == name:
                    s["tag_main"] = f"{name}本机"
                if not s.get("tag_argo") or s.get("tag_argo", "").endswith("-Argo") or s.get("tag_argo") == name:
                    s["tag_argo"] = f"{name}优选"
                cfg["servers"].append(s)
                existing_keys.add(key)
                restored_count += 1

        if restored_count > 0:
            save_config_unlocked(cfg)

    return jsonify({
        "success": True,
        "restored_count": restored_count,
        "total_count": len(cfg.get("servers", [])),
        "message": f"成功从浏览器本地备份中恢复 {restored_count} 台 VPS 主机！"
    })

@app.route('/api/server/backup_status', methods=['GET'])
def backup_status():
    """Returns available backup files and their server counts for user diagnostics."""
    backups = []
    for cand in find_all_backup_configs():
        try:
            sz = os.path.getsize(cand)
            with open(cand, 'r', encoding='utf-8') as f:
                d = json.load(f)
                srvs = d.get("servers", []) if isinstance(d, dict) else []
                backups.append({
                    "path": cand,
                    "size_bytes": sz,
                    "servers_count": len(srvs),
                    "modified_time": datetime.fromtimestamp(os.path.getmtime(cand)).strftime("%Y-%m-%d %H:%M:%S")
                })
        except Exception:
            pass
    return jsonify({"success": True, "backups": backups})


# ------------------------------------------------------------------------------
# Routes: Pre-flight Check & Deployment Tasks
# ------------------------------------------------------------------------------
@app.route('/api/check_env/<server_id>', methods=['POST'])
def check_env(server_id):
    cfg = load_config()
    server = next((s for s in cfg.get("servers", []) if str(s.get("id")) == str(server_id)), None)
    if not server:
        return jsonify({"success": False, "message": "服务器不存在"}), 404

    sname = server.get("name") or server.get("host")
    task_id = create_task("check_env", server_id, f"测环境: {sname}")
    append_task_log(task_id, f"发起对 [{sname}] ({server.get('host')}:{server.get('port', 22)}) 的系统环境与网络延迟测试...", step="准备连接", progress=10)

    def worker():
        host = server.get("host")
        port = server.get("port", 22)
        user = server.get("user", "root")
        pwd = server.get("password")
        key = server.get("private_key")

        runner = SSHRunner(host, port, user, pwd, key, timeout=10)
        start_t = time.time()
        try:
            append_task_log(task_id, f"正在建立 SSH 连接到 {host}:{port} (用户: {user})...", step="建立SSH连接", progress=25)
            runner.connect()
            latency_ms = round((time.time() - start_t) * 1000, 1)
            append_task_log(task_id, f"[OK] SSH 连接成功！TCP/SSH往返延迟: {latency_ms}ms", step="检测系统参数", progress=45)

            code, out = runner.run_cmd(
                "uname -m; cat /etc/os-release 2>/dev/null | grep -E '^(ID|VERSION_ID)=' || true; echo '---BBR_CHECK---'; sysctl -n net.ipv4.tcp_congestion_control 2>/dev/null || echo 'unknown'; sysctl -n net.core.default_qdisc 2>/dev/null || echo 'unknown'",
                timeout=15
            )
            lines = out.strip().splitlines()
            arch = lines[0] if len(lines) > 0 else "unknown"
            os_id = "Linux"
            bbr_cc = "unknown"
            bbr_qdisc = "unknown"

            in_bbr = False
            bbr_lines = []
            for line in lines[1:]:
                if "---BBR_CHECK---" in line:
                    in_bbr = True
                    continue
                if in_bbr:
                    bbr_lines.append(line.strip())
                else:
                    if line.startswith("ID="):
                        os_id = line.replace("ID=", "").strip('"\n ')

            if len(bbr_lines) >= 1 and bbr_lines[0]:
                bbr_cc = bbr_lines[0]
            if len(bbr_lines) >= 2 and bbr_lines[1]:
                bbr_qdisc = bbr_lines[1]

            bbr_str = f"{bbr_cc}+{bbr_qdisc}"
            append_task_log(task_id, f"[OK] 系统发行版: {os_id} | CPU架构: {arch} | 网络拥塞算法: {bbr_str}", step="更新配置记录", progress=85)

            with config_lock:
                cur_cfg = load_config()
                for s in cur_cfg.get("servers", []):
                    if str(s.get("id")) == str(server_id):
                        s["latency_ms"] = latency_ms
                        s["os_info"] = f"{os_id} ({arch})"
                        s["bbr_info"] = bbr_str
                        break
                save_config_unlocked(cur_cfg)

            append_task_log(task_id, f"🎉 [{sname}] 环境与延迟检测全部完成！延迟: {latency_ms}ms", step="测试完成", progress=100)
            finish_task(task_id, success=True)
        except Exception as e:
            append_task_log(task_id, f"[ERR] 连接检测失败: {str(e)}", step="连接异常", progress=100)
            finish_task(task_id, success=False, error=str(e))
        finally:
            runner.close()

    t = threading.Thread(target=worker, daemon=True)
    t.start()
    return jsonify({"success": True, "task_id": task_id, "message": f"已对 [{sname}] 启动环境检测任务"})


@app.route('/api/cn_check/<server_id>', methods=['POST'])
def cn_check(server_id):
    cfg = load_config()
    server = next((x for x in cfg.get("servers", []) if str(x.get("id")) == str(server_id)), None)
    if not server:
        return jsonify({"success": False, "message": "服务器不存在"}), 404
    sname = server.get("name") or server.get("host")
    use_fwd = _has_forward_cn_probe(cfg)
    mode_desc = f"国内探针({cfg.get('global', {}).get('cn_probe_host')})正向探测" if use_fwd else "免探针机·VPS反向探测国内三网TCP/ICMP"
    task_id = create_task("cn_check", server_id, f"国内探活: {sname}")
    t_info = _extract_server_probe_target(server, cfg=cfg)
    ports_preview = (t_info.get("proxy_tcp_ports") or []) + [t_info.get("ssh_port")]
    append_task_log(task_id, f"[{mode_desc}] 目标: [{sname}] {server.get('host')} (候选端口: {ports_preview})...", step="发起探测", progress=20)

    def worker():
        try:
            r = cn_probe_one(server, cfg=cfg)
            with config_lock:
                cur = load_config()
                for x in cur.get("servers", []):
                    if str(x.get("id")) == str(server_id):
                        x["cn_status"] = r
                        break
                save_config_unlocked(cur)
            _auto_update(str(server_id), "cn_status", r)
            threading.Thread(target=sync_health_to_sub_panel, daemon=True).start()
            if r.get("proxy_port_blocked"):
                append_task_log(task_id, f"[WARN] 主机 SSH/ICMP 可达，但代理端口 {t_info.get('proxy_tcp_ports')} 国内不通（疑似端口被封或服务未监听）", step="完成", progress=100)
                finish_task(task_id, success=True)
            elif r.get("reachable"):
                p_lbl = f":{r.get('tcp_port')}" if r.get("tcp_port") else ""
                append_task_log(task_id, f"[OK] 国内可达（{r.get('method')}）TCP{p_lbl}={r.get('tcp_ms') if r.get('tcp_ms') is not None else '-'}ms / ICMP={r.get('ping_ms') if r.get('ping_ms') is not None else '-'}ms", step="完成", progress=100)
                finish_task(task_id, success=True)
            else:
                append_task_log(task_id, f"[ERR] 国内不可达：尝试端口 {r.get('ports_tried')} 与 ICMP/UDP 全部失败（{r.get('err')}）", step="完成", progress=100)
                finish_task(task_id, success=False, error=r.get("err") or "unreachable")
        except Exception as e:
            append_task_log(task_id, f"[ERR] 探测失败: {e}", step="异常", progress=100)
            finish_task(task_id, success=False, error=str(e))

    threading.Thread(target=worker, daemon=True).start()
    return jsonify({"success": True, "task_id": task_id, "message": f"已对 [{sname}] 发起国内探活"})

@app.route('/api/cn_check_all', methods=['POST'])
def cn_check_all():
    data = request.get_json(silent=True) or {}
    req_sids = [str(x) for x in (data.get("server_ids") or [])]
    cfg = load_config()
    servers = cfg.get("servers", [])
    if req_sids:
        servers = [s for s in servers if str(s.get("id")) in req_sids]
    if not servers:
        return jsonify({"success": False, "message": "当前没有选定任何 VPS"}), 400
    scope = f"选中 {len(servers)} 台" if req_sids else f"全部 {len(servers)} 台"
    use_fwd = _has_forward_cn_probe(cfg)
    mode_desc = f"国内探针({cfg.get('global', {}).get('cn_probe_host')})分片正向探测" if use_fwd else "免探针机·并发反向探测国内三网TCP/ICMP"
    task_id = create_task("cn_check_all", "", f"国内探活: {scope}")
    append_task_log(task_id, f"开始批量国内探活（{scope}｜模式: {mode_desc}）...", step="发起探测", progress=5)

    def _log_and_count(srv, rec, pct):
        name = srv.get("name") or srv.get("host")
        if rec.get("proxy_port_blocked"):
            append_task_log(task_id, f"[WARN] {name} 主机可达但代理端口不通 (疑似代理端口被封)", progress=pct)
            return "bad"
        if rec.get("reachable"):
            lat = f"TCP:{rec.get('tcp_port') or ''} {rec['tcp_ms']}ms" if rec.get("tcp_ms") is not None else (
                f"ICMP {rec['ping_ms']}ms" if rec.get("ping_ms") is not None else "UDP在线"
            )
            append_task_log(task_id, f"[OK] {name} 国内可达 ({rec.get('method')} | {lat})", progress=pct)
            return "ok"
        append_task_log(task_id, f"[WARN] {name} 国内不可达 ({rec.get('err') or 'Timeout'})", progress=pct)
        return "bad"

    def worker():
        ok = bad = fail = 0
        done_cnt = 0
        if use_fwd:
            chunk_size = 15
            for start in range(0, len(servers), chunk_size):
                batch = servers[start:start + chunk_size]
                targets = [_extract_server_probe_target(s, cfg=cfg) for s in batch]
                try:
                    batch_res = cn_probe_run(targets)
                    res_by_id = {str(r.get("id") or ""): r for r in batch_res}
                    updates = {}
                    for idx, srv in enumerate(batch):
                        done_cnt += 1
                        pct = int(done_cnt / len(servers) * 95)
                        sid = str(srv.get("id") or "")
                        name = srv.get("name") or srv.get("host")
                        r = res_by_id.get(sid) or (batch_res[idx] if idx < len(batch_res) else None)
                        if not r:
                            fail += 1
                            append_task_log(task_id, f"[ERR] {name} 探针未返回结果", progress=pct)
                            continue
                        rec = _cn_record(r, probe_mode="forward")
                        updates[sid] = rec
                        _auto_update(sid, "cn_status", rec)
                        verdict = _log_and_count(srv, rec, pct)
                        if verdict == "ok":
                            ok += 1
                        else:
                            bad += 1
                    if updates:
                        with config_lock:
                            cur = load_config()
                            for x in cur.get("servers", []):
                                xid = str(x.get("id") or "")
                                if xid in updates:
                                    x["cn_status"] = updates[xid]
                            save_config_unlocked(cur)
                except Exception as e:
                    fail += len(batch)
                    done_cnt += len(batch)
                    append_task_log(task_id, f"[ERR] 国内探针批次执行异常: {e}", progress=int(done_cnt / len(servers) * 95))
        else:
            from concurrent.futures import ThreadPoolExecutor as _TPE
            updates = {}
            def _rev_one(srv):
                return srv, cn_reverse_probe_one(srv, cfg=cfg)
            with _TPE(max_workers=min(8, len(servers))) as ex:
                for srv, rec in ex.map(_rev_one, servers):
                    done_cnt += 1
                    pct = int(done_cnt / len(servers) * 95)
                    sid = str(srv.get("id") or "")
                    updates[sid] = rec
                    _auto_update(sid, "cn_status", rec)
                    verdict = _log_and_count(srv, rec, pct)
                    if verdict == "ok":
                        ok += 1
                    else:
                        bad += 1
            if updates:
                with config_lock:
                    cur = load_config()
                    for x in cur.get("servers", []):
                        xid = str(x.get("id") or "")
                        if xid in updates:
                            x["cn_status"] = updates[xid]
                    save_config_unlocked(cur)

        # 后台联动同步健康状态至订阅管理面板
        threading.Thread(target=sync_health_to_sub_panel, daemon=True).start()
        append_task_log(task_id, f"完成：可达 {ok} 台 / 不可达或端口异常 {bad} 台 / 探针异常 {fail} 台", step="完成", progress=100)
        finish_task(task_id, success=True)

    threading.Thread(target=worker, daemon=True).start()
    return jsonify({"success": True, "task_id": task_id, "message": f"已发起批量国内探活（{scope}）"})

@app.route('/api/deploy/<server_id>', methods=['POST'])
def deploy_server(server_id):
    cfg = load_config()
    server = next((s for s in cfg.get("servers", []) if str(s.get("id")) == str(server_id)), None)
    if not server:
        return jsonify({"success": False, "message": "服务器不存在"}), 404

    task_id = create_task("deploy", server_id, server.get("name", server.get("host")))
    t = threading.Thread(target=deploy_server_worker, args=(task_id, server_id), daemon=True)
    t.start()
    return jsonify({"success": True, "task_id": task_id})

@app.route('/api/deploy_all', methods=['POST'])
def deploy_all():
    data = request.get_json(silent=True) or {}
    req_sids = [str(x) for x in (data.get('server_ids') or [])]
    cfg = load_config()
    servers = cfg.get("servers", [])
    if req_sids:
        servers = [s for s in servers if str(s.get("id")) in req_sids]
    if not servers:
        return jsonify({"success": False, "message": "当前没有选定任何 VPS 或集群列表为空"}), 400

    task_ids = []
    concurrency = int(cfg.get("global", {}).get("concurrency", 5))
    semaphore = threading.Semaphore(concurrency)

    def worker_wrapper(tid, sid):
        with semaphore:
            deploy_server_worker(tid, sid)

    for server in servers:
        sid = server.get("id")
        tid = create_task("deploy", sid, server.get("name", server.get("host")))
        task_ids.append(tid)
        t = threading.Thread(target=worker_wrapper, args=(tid, sid), daemon=True)
        t.start()

    return jsonify({"success": True, "task_ids": task_ids, "count": len(task_ids)})

@app.route('/api/tasks/<task_id>', methods=['GET'])
def get_task_status(task_id):
    with tasks_lock:
        task = tasks.get(task_id)
        if not task:
            return jsonify({"success": False, "message": "任务不存在"}), 404
        return jsonify({"success": True, "data": task})

@app.route('/api/tasks/recent', methods=['GET'])
def get_recent_tasks():
    with tasks_lock:
        limit_arg = request.args.get('limit', '200')
        try:
            limit = int(limit_arg)
        except Exception:
            limit = 200
        sorted_tasks = sorted(tasks.values(), key=lambda t: t.get('created_at', ''), reverse=True)
        recent = []
        target_tasks = sorted_tasks[:limit] if limit > 0 else sorted_tasks
        for t in target_tasks:
            recent.append({
                "id": t["id"],
                "type": t.get("type"),
                "server_id": t.get("server_id"),
                "server_name": t.get("server_name"),
                "status": t.get("status"),
                "progress": t.get("progress"),
                "step": t.get("step"),
                "created_at": t.get("created_at"),
                "log_count": len(t.get("logs", []))
            })
        latest_id = sorted_tasks[0]["id"] if sorted_tasks else None
        return jsonify({"success": True, "tasks": recent, "latest_id": latest_id})

# ------------------------------------------------------------------------------
# Routes: Cluster Health Inspection & Unlock Testing
# ------------------------------------------------------------------------------
def inspect_server_sync(server):
    host = server.get("host")
    port = server.get("port", 22)
    user = server.get("user", "root")
    pwd = server.get("password")
    key = server.get("private_key")

    runner = SSHRunner(host, port, user, pwd, key, timeout=8)
    start_t = time.time()
    try:
        runner.connect()
        latency = round((time.time() - start_t) * 1000, 1)

        inspect_script = r'''
echo "---SB_STATUS---"
if systemctl is-active sing-box >/dev/null 2>&1; then
    echo "active"
elif command -v rc-service >/dev/null 2>&1 && rc-service sing-box status 2>/dev/null | grep -qi "started"; then
    echo "active"
elif [ -x /etc/init.d/sing-box ] && /etc/init.d/sing-box status 2>/dev/null | grep -qi "started"; then
    echo "active"
elif pidof sing-box >/dev/null 2>&1; then
    echo "active"
elif pgrep -f "sing-box" >/dev/null 2>&1; then
    echo "active"
elif [ -f /run/sing-box.pid ] && kill -0 "$(cat /run/sing-box.pid 2>/dev/null)" 2>/dev/null; then
    echo "active"
else
    rc-service sing-box status 2>/dev/null || systemctl is-active sing-box 2>/dev/null || pgrep -f sing-box 2>/dev/null || echo "inactive"
fi
echo "---ARGO_STATUS---"
if systemctl is-active cloudflared >/dev/null 2>&1; then
    echo "active"
elif command -v rc-service >/dev/null 2>&1 && rc-service cloudflared status 2>/dev/null | grep -qi "started"; then
    echo "active"
elif [ -x /etc/init.d/cloudflared ] && /etc/init.d/cloudflared status 2>/dev/null | grep -qi "started"; then
    echo "active"
elif pidof cloudflared >/dev/null 2>&1 || pgrep -f "cloudflared" >/dev/null 2>&1; then
    echo "active"
else
    rc-service cloudflared status 2>/dev/null || systemctl is-active cloudflared 2>/dev/null || echo "inactive"
fi
echo "---XRAY_ARGO_STATUS---"
if systemctl is-active xray-argo >/dev/null 2>&1 || pgrep -f "xray-argo" >/dev/null 2>&1; then
    echo "active"
else
    echo "inactive"
fi
echo "---ARGO_META---"
grep -E '^SB_ARGO_(TRANSPORT|MODE|DOMAIN)=' /etc/sing-box/.sb_state 2>/dev/null || true
echo "---PORTS---"
ss -lntu 2>/dev/null | awk '{print $1,$5}' || netstat -lntu 2>/dev/null | awk '{print $1,$4}'
echo "---IPS---"
timeout 3 curl -s4 -m 3 ip.sb 2>/dev/null || true
echo ""
timeout 2 curl -s6 -m 2 ip.sb 2>/dev/null || true
echo "---BBR---"
sysctl -n net.ipv4.tcp_congestion_control 2>/dev/null || cat /proc/sys/net/ipv4/tcp_congestion_control 2>/dev/null || echo "unknown"
sysctl -n net.core.default_qdisc 2>/dev/null || cat /proc/sys/net/core/default_qdisc 2>/dev/null || echo "unknown"
'''
        code, out = runner.run_cmd(inspect_script, timeout=25)

        sb_status = "inactive"
        argo_status = "inactive"
        xray_argo_status = "inactive"
        argo_meta = {}
        ports = []
        ipv4 = ""
        ipv6 = ""
        bbr_lines = []

        current_sec = ""
        for line in out.splitlines():
            line_str = line.strip()
            if line_str.startswith("---") and line_str.endswith("---"):
                current_sec = line_str
                continue
            if current_sec == "---SB_STATUS---" and line_str:
                lower = line_str.lower()
                if any(k in lower for k in ("active", "started", "running")) or line_str.isdigit():
                    sb_status = "active"
            elif current_sec == "---ARGO_STATUS---" and line_str:
                lower = line_str.lower()
                if any(k in lower for k in ("active", "started", "running")) or line_str.isdigit():
                    argo_status = "active"
            elif current_sec == "---XRAY_ARGO_STATUS---" and line_str:
                if "active" in line_str.lower() and "inactive" not in line_str.lower():
                    xray_argo_status = "active"
            elif current_sec == "---ARGO_META---" and "=" in line_str:
                k, v = line_str.split("=", 1)
                argo_meta[k.strip()] = v.strip().strip('"')
            elif current_sec == "---PORTS---" and line_str:
                ports.append(line_str)
            elif current_sec == "---IPS---" and line_str:
                if "." in line_str and not ipv4:
                    ipv4 = line_str
                elif ":" in line_str and not ipv6:
                    ipv6 = line_str
            elif current_sec == "---BBR---" and line_str:
                bbr_lines.append(line_str)

        bbr_str = ""
        if len(bbr_lines) >= 2:
            bbr_str = f"{bbr_lines[0]}+{bbr_lines[1]}"
        elif len(bbr_lines) == 1:
            bbr_str = bbr_lines[0]

        return {
            "success": True,
            "latency_ms": latency,
            "singbox_running": (sb_status == "active"),
            "argo_running": (argo_status == "active"),
            "xray_argo_running": (xray_argo_status == "active"),
            "argo_transport": argo_meta.get("SB_ARGO_TRANSPORT", ""),
            "argo_domain": argo_meta.get("SB_ARGO_DOMAIN", ""),
            "ipv4": ipv4,
            "ipv6": ipv6,
            "bbr": bbr_str,
            "ports_count": len(ports),
            "checked_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        }
    except Exception as e:
        return {
            "success": False,
            "error": str(e),
            "checked_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        }
    finally:
        runner.close()

@app.route('/api/inspect/<server_id>', methods=['POST'])
def inspect_single(server_id):
    cfg = load_config()
    server = next((s for s in cfg.get("servers", []) if str(s.get("id")) == str(server_id)), None)
    if not server:
        return jsonify({"success": False, "message": "服务器不存在"}), 404

    res = inspect_server_sync(server)
    with config_lock:
        cur_cfg = load_config()
        for s in cur_cfg.get("servers", []):
            if str(s.get("id")) == str(server_id):
                s["last_check_result"] = res
                if res.get("success"):
                    s["status"] = "online" if res.get("singbox_running") else "warning"
                    s["latency_ms"] = res.get("latency_ms")
                    if res.get("bbr"):
                        s["bbr_info"] = res.get("bbr")
                else:
                    s["status"] = "error"
                break
        save_config_unlocked(cur_cfg)

    return jsonify({"success": True, "data": res})

@app.route('/api/inspect_all', methods=['POST'])
def inspect_all():
    data = request.get_json(silent=True) or {}
    req_sids = [str(x) for x in (data.get('server_ids') or [])]
    cfg = load_config()
    servers = cfg.get("servers", [])
    if req_sids:
        servers = [s for s in servers if str(s.get("id")) in req_sids]
    if not servers:
        return jsonify({"success": False, "message": "当前没有选定任何 VPS 或集群列表为空"}), 400

    task_desc = f"健康巡检 ({len(servers)}台)" if len(servers) > 1 else f"单机巡检: {servers[0].get('name') or servers[0].get('host')}"
    task_id = create_task("inspect", "cluster", task_desc)
    append_task_log(task_id, f"正在对 {len(servers)} 台 VPS 启动健康巡检与延迟探测...", step="准备巡检", progress=5)

    def run_all_inspect():
        from concurrent.futures import ThreadPoolExecutor, as_completed
        total = len(servers)
        online_count = 0
        done_count = 0
        max_w = min(max(1, int(cfg.get("global", {}).get("concurrency", 5))), total, 12)
        append_task_log(task_id, f"并发数 {max_w}，开始并行巡检 {total} 台 VPS...", step="并行巡检中", progress=10)

        def inspect_one(srv):
            return srv, inspect_server_sync(srv)

        with ThreadPoolExecutor(max_workers=max_w) as ex:
            futs = [ex.submit(inspect_one, s) for s in servers]
            for fut in as_completed(futs):
                s, res = fut.result()
                done_count += 1
                sid = s.get("id")
                sname = s.get("name") or s.get("host")
                pct = int(10 + (done_count / total) * 85)
                with config_lock:
                    cur = load_config()
                    for target in cur.get("servers", []):
                        if str(target.get("id")) == str(sid):
                            target["last_check_result"] = res
                            if res.get("success"):
                                target["status"] = "online" if res.get("singbox_running") else "warning"
                                target["latency_ms"] = res.get("latency_ms")
                                if res.get("bbr"):
                                    target["bbr_info"] = res.get("bbr")
                                if res.get("argo_domain") and target.get("argo_mode") == "quick":
                                    target["argo_domain"] = res.get("argo_domain")
                            else:
                                target["status"] = "error"
                            break
                    save_config_unlocked(cur)

                if res.get("success"):
                    status_desc = "🟢 服务运行中" if res.get("singbox_running") else "🟡 核心进程未在运行"
                    bbr_desc = res.get("bbr") or "未知"
                    argo_tag = ""
                    if res.get("argo_running"):
                        at = res.get("argo_transport") or s.get("argo_transport") or "argo"
                        xr = "+XHTTP" if res.get("xray_argo_running") else ""
                        argo_tag = f" | Argo: {at}{xr}"
                    append_task_log(task_id, f"[OK] [{sname}] {status_desc} | 延迟: {res.get('latency_ms')}ms | BBR: {bbr_desc}{argo_tag}", step=f"巡检中 ({done_count}/{total})", progress=pct)
                    if res.get("singbox_running"):
                        online_count += 1
                else:
                    append_task_log(task_id, f"[ERR] [{sname}] 巡检失败: {res.get('error')}", step=f"巡检中 ({done_count}/{total})", progress=pct)

        threading.Thread(target=sync_health_to_sub_panel, daemon=True).start()
        append_task_log(task_id, f"🎉 并行巡检任务全部完成！正常运行: {online_count}/{total} 台", step="巡检完毕", progress=100)
        finish_task(task_id, success=True)

    t = threading.Thread(target=run_all_inspect, daemon=True)
    t.start()
    return jsonify({"success": True, "task_id": task_id, "message": "已启动健康巡检任务"})

@app.route('/api/test_unlock/<server_id>', methods=['POST'])
def test_unlock(server_id):
    cfg = load_config()
    server = next((s for s in cfg.get("servers", []) if str(s.get("id")) == str(server_id)), None)
    if not server:
        return jsonify({"success": False, "message": "服务器不存在"}), 404

    host = server.get("host")
    port = server.get("port", 22)
    user = server.get("user", "root")
    pwd = server.get("password")
    key = server.get("private_key")

    runner = SSHRunner(host, port, user, pwd, key, timeout=8)
    try:
        runner.connect()
        test_script = r'''
UA="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
# Test OpenAI / ChatGPT
OPENAI_CODE="$(curl -s4m6 -A "$UA" -o /dev/null -w "%{http_code}" https://ios.chat.openai.com/public-api/mobile/server_status/v1 2>/dev/null || echo "000")"
# Test Claude
CLAUDE_CODE="$(curl -s4m6 -A "$UA" -o /dev/null -w "%{http_code}" https://claude.ai/login 2>/dev/null || echo "000")"
# Test Google Gemini
GEMINI_BODY="$(curl -s4Lm6 -A "$UA" https://gemini.google.com/ 2>/dev/null | head -c 8000 || true)"
if echo "$GEMINI_BODY" | grep -qiE '45631641|gemini\.google\.com/app|BardChatUi'; then GEMINI_OK="yes"; else GEMINI_OK="no"; fi
# Test YouTube
YT_CODE="$(curl -s4m6 -A "$UA" -o /dev/null -w "%{http_code}" https://www.youtube.com/premium 2>/dev/null || echo "000")"
# Test Netflix (non-original title)
NF_CODE="$(curl -s4m6 -A "$UA" -o /dev/null -w "%{http_code}" https://www.netflix.com/title/80018499 2>/dev/null || echo "000")"
# Test TikTok
TT_REG="$(curl -s4m6 -A "$UA" https://www.tiktok.com/api/v1/item_list/ 2>/dev/null | grep -oE '"region":"[A-Z]{2}"' | head -n1 | cut -d'"' -f4 || true)"
if [ -z "$TT_REG" ]; then
  TT_CODE="$(curl -s4m6 -A "$UA" -o /dev/null -w "%{http_code}" https://www.tiktok.com/ 2>/dev/null || echo "000")"
else
  TT_CODE="200:${TT_REG}"
fi

echo "UNLOCK_RES:{\"openai\":\"$OPENAI_CODE\",\"claude\":\"$CLAUDE_CODE\",\"gemini\":\"$GEMINI_OK\",\"youtube\":\"$YT_CODE\",\"netflix\":\"$NF_CODE\",\"tiktok\":\"$TT_CODE\"}"
'''
        code, out = runner.run_cmd(test_script, timeout=30)
        unlock_info = {}
        for line in out.splitlines():
            if line.startswith("UNLOCK_RES:"):
                try:
                    unlock_info = json.loads(line.replace("UNLOCK_RES:", "").strip())
                except Exception:
                    pass

        # Interpret status
        openai_status = "原生支持" if unlock_info.get("openai") in ["200", "403"] else "受限/阻断"
        claude_status = "原生支持" if unlock_info.get("claude") in ["200", "302", "403"] else "受限/阻断"
        gemini_status = "原生支持" if unlock_info.get("gemini") == "yes" else "受限/需分流"
        youtube_status = "解锁" if unlock_info.get("youtube") == "200" else "受限"
        netflix_status = "完整解锁" if unlock_info.get("netflix") == "200" else "仅自制剧/受限"
        tt_raw = str(unlock_info.get("tiktok") or "")
        if tt_raw.startswith("200:"):
            tiktok_status = f"解锁 ({tt_raw.split(':', 1)[1]})"
        elif tt_raw == "200":
            tiktok_status = "解锁"
        else:
            tiktok_status = "受限"

        result = {
            "openai": openai_status,
            "claude": claude_status,
            "gemini": gemini_status,
            "youtube": youtube_status,
            "netflix": netflix_status,
            "tiktok": tiktok_status,
            "raw": unlock_info
        }

        with config_lock:
            cur_cfg = load_config()
            for s in cur_cfg.get("servers", []):
                if str(s.get("id")) == str(server_id):
                    s.setdefault("last_check_result", {})["unlock"] = result
                    break
            save_config_unlocked(cur_cfg)

        return jsonify({"success": True, "data": result})
    except Exception as e:
        return jsonify({"success": False, "message": f"解锁测试失败: {str(e)}"}), 500
    finally:
        runner.close()

# ------------------------------------------------------------------------------
# Routes: Batch Import & Export
# ------------------------------------------------------------------------------
def is_ip_or_domain(val: str) -> bool:
    val = val.strip()
    parts = val.split('.')
    if len(parts) == 4 and all(p.isdigit() and 0 <= int(p) <= 255 for p in parts):
        return True
    if ':' in val or re.match(r'^[a-zA-Z0-9][-a-zA-Z0-9.]+\.[a-zA-Z]{2,}$', val):
        return True
    return False

def parse_import_line(line: str, name_prefix: str = "", index: int = 1, total_count: int = 1):
    line = line.strip()
    if not line or line.startswith('#'):
        return None

    custom_name = ""
    host, port, user, pwd = "", 22, "root", ""

    if '#' in line and not line.startswith('#'):
        custom_name, line = line.split('#', 1)
        custom_name = custom_name.strip()
        line = line.strip()

    if "@" in line:
        auth_part, host_part = line.split("@", 1)
        if ":" in auth_part:
            aparts = auth_part.split(":")
            if len(aparts) == 3 and not is_ip_or_domain(aparts[0]):
                custom_name, user, pwd = aparts[0], aparts[1], aparts[2]
            else:
                user, pwd = aparts[0], ":".join(aparts[1:])
        else:
            user = auth_part

        if ":" in host_part:
            hparts = host_part.split(":")
            host = hparts[0]
            port = int(hparts[1]) if hparts[1].isdigit() else 22
            if len(hparts) >= 3 and not custom_name:
                custom_name = ":".join(hparts[2:])
        else:
            host = host_part

    elif ":" in line:
        parts = [p.strip() for p in line.split(":")]
        if len(parts) >= 5:
            if not is_ip_or_domain(parts[0]) and is_ip_or_domain(parts[1]):
                custom_name = parts[0]
                host = parts[1]
                port = int(parts[2]) if parts[2].isdigit() else 22
                user = parts[3]
                pwd = ":".join(parts[4:])
            elif is_ip_or_domain(parts[0]):
                host = parts[0]
                port = int(parts[1]) if parts[1].isdigit() else 22
                user = parts[2]
                pwd = parts[3]
                custom_name = ":".join(parts[4:])
            else:
                custom_name = parts[0]
                host = parts[1]
                port = int(parts[2]) if parts[2].isdigit() else 22
                user = parts[3]
                pwd = ":".join(parts[4:])
        elif len(parts) == 4:
            if not is_ip_or_domain(parts[0]) and is_ip_or_domain(parts[1]):
                custom_name, host, port_str, pwd = parts[0], parts[1], parts[2], parts[3]
                port = int(port_str) if port_str.isdigit() else 22
                user = "root"
            else:
                host, port_str, user, pwd = parts[0], parts[1], parts[2], parts[3]
                port = int(port_str) if port_str.isdigit() else 22
        elif len(parts) == 3:
            if not is_ip_or_domain(parts[0]) and is_ip_or_domain(parts[1]):
                custom_name, host, pwd = parts[0], parts[1], parts[2]
                port, user = 22, "root"
            else:
                host, port_str, pwd = parts[0], parts[1], parts[2]
                port = int(port_str) if port_str.isdigit() else 22
                user = "root"
        elif len(parts) == 2:
            host, pwd = parts[0], parts[1]
            port, user = 22, "root"
    else:
        parts = line.split()
        if len(parts) >= 5:
            if not is_ip_or_domain(parts[0]) and is_ip_or_domain(parts[1]):
                custom_name, host, port_str, user, pwd = parts[0], parts[1], parts[2], parts[3], parts[4]
                port = int(port_str) if port_str.isdigit() else 22
            else:
                host, port_str, user, pwd, custom_name = parts[0], parts[1], parts[2], parts[3], " ".join(parts[4:])
                port = int(port_str) if port_str.isdigit() else 22
        elif len(parts) == 4:
            host, port_str, user, pwd = parts[0], parts[1], parts[2], parts[3]
            port = int(port_str) if port_str.isdigit() else 22
        elif len(parts) == 3:
            host, port_str, pwd = parts[0], parts[1], parts[2]
            port = int(port_str) if port_str.isdigit() else 22
        elif len(parts) == 2:
            host, pwd = parts[0], parts[1]

    if not host:
        return None

    if custom_name:
        final_name = custom_name.strip()
    elif name_prefix.strip():
        prefix = name_prefix.strip()
        final_name = prefix if total_count == 1 else f"{prefix}-{index}"
    else:
        final_name = f"VPS-{host.split('.')[-1] if '.' in host else host[:6]}"

    return {
        "name": final_name,
        "host": host.strip(),
        "port": port,
        "user": user.strip(),
        "password": pwd.strip()
    }

def test_ssh_connectivity(host, port=22, user="root", pwd="", key="", timeout=7):
    """Test SSH connectivity and return latency and OS info."""
    start_t = time.time()
    runner = SSHRunner(host, port, user, pwd, key, timeout=timeout)
    try:
        runner.connect()
        latency = round((time.time() - start_t) * 1000, 1)
        code, out = runner.run_cmd("cat /etc/os-release 2>/dev/null | grep -E '^(PRETTY_NAME|NAME)=' | head -n1 | cut -d= -f2 | tr -d '\"' || uname -sr", timeout=5)
        os_info = out.strip() if out and code == 0 else "Linux"
        return {
            "success": True,
            "latency": latency,
            "os_info": os_info,
            "message": "连接正常"
        }
    except Exception as e:
        latency = round((time.time() - start_t) * 1000, 1)
        err_msg = str(e)
        if "Authentication failed" in err_msg or "password" in err_msg.lower():
            friendly_err = "认证失败 (密码错误)"
        elif "timed out" in err_msg.lower() or "timeout" in err_msg.lower():
            friendly_err = "连接超时 (端口未响应)"
        elif "Connection refused" in err_msg:
            friendly_err = "连接被拒 (端口未开放)"
        else:
            friendly_err = f"连接失败: {err_msg[:30]}"
        return {
            "success": False,
            "latency": latency,
            "os_info": "",
            "message": friendly_err
        }
    finally:
        runner.close()

PENDING_BATCH = {}
PENDING_BATCH_LOCK = threading.RLock()


@app.route('/api/batch_test_connection', methods=['POST'])
def batch_test_connection():
    data = request.get_json() or {}
    text = data.get("text", "")
    name_prefix = data.get("name_prefix", "").strip()

    lines = [l.strip() for l in text.strip().splitlines() if l.strip() and not l.strip().startswith('#')]
    parsed_items = []
    for idx, line in enumerate(lines, 1):
        item = parse_import_line(line, name_prefix=name_prefix, index=idx, total_count=len(lines))
        if item:
            parsed_items.append(item)

    if not parsed_items:
        return jsonify({"success": False, "message": "未能识别出有效的 VPS 主机条目，请检查输入格式"}), 400

    from concurrent.futures import ThreadPoolExecutor

    def worker(item):
        res = test_ssh_connectivity(
            host=item["host"],
            port=item["port"],
            user=item["user"],
            pwd=item["password"],
            timeout=7
        )
        # 不回传密码：凭据留在服务端一次性批次缓存里
        return {
            "name": item["name"],
            "host": item["host"],
            "port": item["port"],
            "user": item["user"],
            "success": res["success"],
            "latency": res.get("latency", 0),
            "os_info": res.get("os_info", ""),
            "message": res.get("message", "")
        }

    with ThreadPoolExecutor(max_workers=min(12, len(parsed_items))) as executor:
        results = list(executor.map(worker, parsed_items))

    import secrets as _secrets
    batch_token = _secrets.token_urlsafe(18)
    now_ts = time.time()
    with PENDING_BATCH_LOCK:
        for k in [k for k, v in PENDING_BATCH.items() if now_ts - v.get("ts", 0) > 900]:
            PENDING_BATCH.pop(k, None)
        PENDING_BATCH[batch_token] = {
            "ts": now_ts,
            "items": {f'{it["host"]}:{int(it["port"])}': it for it in parsed_items},
        }

    success_count = sum(1 for r in results if r["success"])
    fail_count = len(results) - success_count

    return jsonify({
        "success": True,
        "results": results,
        "batch_token": batch_token,
        "total": len(results),
        "success_count": success_count,
        "fail_count": fail_count
    })

@app.route('/api/batch_import', methods=['POST'])
def batch_import():
    data = request.get_json() or {}
    items = data.get("items")
    text = data.get("text", "")
    name_prefix = data.get("name_prefix", "").strip()
    batch_token = (data.get("batch_token") or "").strip()
    pending = None
    if batch_token:
        with PENDING_BATCH_LOCK:
            rec = PENDING_BATCH.get(batch_token)
            if rec and time.time() - rec.get("ts", 0) <= 900:
                pending = rec.get("items") or {}

    to_import = []
    if isinstance(items, list) and items:
        for it in items:
            if it.get("host"):
                to_import.append(it)
    elif text:
        lines = [l.strip() for l in text.strip().splitlines() if l.strip() and not l.strip().startswith('#')]
        for idx, line in enumerate(lines, 1):
            parsed = parse_import_line(line, name_prefix=name_prefix, index=idx, total_count=len(lines))
            if parsed:
                to_import.append(parsed)

    if not to_import:
        return jsonify({"success": False, "message": "未能识别出有效的 VPS 主机条目"}), 400

    with config_lock:
        cfg = load_config()
        existing_hosts = {(s.get("host"), int(s.get("port", 22))) for s in cfg.get("servers", [])}

        imported = []
        skipped = 0
        for item in to_import:
            if pending:
                _key = f'{item.get("host")}:{int(item.get("port", 22))}'
                _src = pending.get(_key)
                if _src:
                    item = dict(item)
                    item["password"] = _src.get("password", "")
                    item["user"] = item.get("user") or _src.get("user", "root")
            host = item.get("host")
            port = int(item.get("port", 22))
            if (host, port) in existing_hosts:
                skipped += 1
                continue

            server_id = str(uuid.uuid4())
            alias = item.get("name") or f"VPS-{host.split('.')[-1] if '.' in host else host[:6]}"
            new_server = {
                "id": server_id,
                "name": alias,
                "host": host,
                "port": port,
                "user": item.get("user", "root"),
                "auth_type": "password",
                "password": item.get("password", ""),
                "private_key": "",
                "tag_main": f"{alias}本机",
                "tag_argo": f"{alias}优选",
                "port_mode": "auto",
                "port_range": "",
                "domain": "",
                "reality_sni": "",
                "argo_enabled": False,
                "argo_mode": "fixed",
                "argo_protocol": cfg.get("global", {}).get("default_argo_protocol", "http2"),
                "argo_domain": "",
                "argo_transport": cfg.get("global", {}).get("default_argo_transport", "xhttp"),
                "argo_xhttp_mode": cfg.get("global", {}).get("default_argo_xhttp_mode", "stream-up"),
                "argo_xhttp_alpn": cfg.get("global", {}).get("default_argo_xhttp_alpn", "h3"),
                "argo_token": "",
                "status": "online" if item.get("success") else "idle",
                "latency": item.get("latency", 0),
                "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            }
            if item.get("os_info"):
                new_server["last_check_result"] = {
                    "os": item["os_info"],
                    "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                }

            cfg["servers"].append(new_server)
            existing_hosts.add((host, port))
            imported.append(sanitize_server_for_client(new_server))

        save_config_unlocked(cfg)
    msg = f"成功导入 {len(imported)} 台 VPS！"
    if skipped > 0:
        msg += f" (已跳过 {skipped} 台重复主机)"
    return jsonify({"success": True, "count": len(imported), "skipped": skipped, "message": msg, "imported": imported})

@app.route('/api/export', methods=['GET'])
def export_config():
    cfg = load_config()
    include_secrets = request.args.get('include_secrets') == '1'
    app.logger.warning("[audit] config export include_secrets=%s ip=%s", include_secrets, get_client_ip())
    if include_secrets:
        content = json.dumps(cfg, ensure_ascii=False, indent=2)
        fname = "vps_cluster_config.json"
    else:
        safe = {
            "global": sanitize_global_for_client(cfg.get("global", {})),
            "servers": [sanitize_server_for_client(s) for s in cfg.get("servers", [])],
        }
        content = json.dumps(safe, ensure_ascii=False, indent=2)
        fname = "vps_cluster_config.redacted.json"
    return Response(
        content,
        mimetype="application/json",
        headers={"Content-Disposition": f"attachment; filename={fname}"}
    )

@app.route('/api/import', methods=['POST'])
def import_config():
    if 'file' not in request.files:
        return jsonify({"success": False, "message": "没有上传文件"}), 400
    f = request.files['file']
    try:
        data = json.load(f)
        if "servers" not in data or "global" not in data:
            return jsonify({"success": False, "message": "配置文件格式不合法"}), 400
        save_config(data)
        return jsonify({"success": True, "message": f"成功恢复配置！包含 {len(data['servers'])} 台服务器"})
    except Exception as e:
        return jsonify({"success": False, "message": f"解析配置文件失败: {str(e)}"}), 400

# ------------------------------------------------------------------------------
# Routes: Batch Operations (Restart, Update Core, Reapply BBR, Uninstall)
# ------------------------------------------------------------------------------
@app.route('/api/batch_ops', methods=['POST'])
def batch_ops():
    data = request.get_json() or {}
    action = data.get("action", "")  # 'restart' | 'update_core' | 'reapply_bbr' | 'uninstall'
    server_ids = data.get("server_ids")  # list or empty for all

    cfg = load_config()
    servers = cfg.get("servers", [])
    if server_ids and len(server_ids) > 0:
        str_sids = [str(x) for x in server_ids]
        targets = [s for s in servers if str(s.get("id")) in str_sids]
    else:
        targets = servers

    if not targets:
        return jsonify({"success": False, "message": "没有选定任何目标 VPS"}), 400

    single_mode = len(targets) == 1
    s_single_name = targets[0].get("name", targets[0].get("host")) if single_mode else ""
    action_names = {
        "restart": f"重启服务: [{s_single_name}]" if single_mode else f"批量重启服务 ({len(targets)}台)",
        "update_core": f"更新Sing-box核心: [{s_single_name}]" if single_mode else f"批量更新Sing-box核心 ({len(targets)}台)",
        "update_xray": f"更新Xray-Argo核心: [{s_single_name}]" if single_mode else f"批量更新Xray-Argo核心 ({len(targets)}台)",
        "update_cloudflared": f"更新CF隧道核心: [{s_single_name}]" if single_mode else f"批量更新CF隧道核心 ({len(targets)}台)",
        "push_nodes": f"推送节点至订阅管理平台: [{s_single_name}]" if single_mode else f"批量推送节点至订阅管理平台 ({len(targets)}台)",
        "update_script": f"更新sb本地管理脚本: [{s_single_name}]" if single_mode else f"批量更新sb本地管理脚本 ({len(targets)}台)",
        "reapply_bbr": f"刷新激活BBR: [{s_single_name}]" if single_mode else f"批量刷新BBR ({len(targets)}台)",
        "uninstall": f"彻底卸载清理: [{s_single_name}]" if single_mode else f"批量彻底卸载清理 ({len(targets)}台)"
    }
    action_desc = action_names.get(action, f"执行操作: {action}")
    task_id = create_task(f"batch_{action}", "cluster", action_desc)

    def run_ops():
        append_task_log(task_id, f"正在对 {len(targets)} 台 VPS 下发任务: [{action_desc}]...", step="下发指令", progress=10)
        success_count = 0
        concurrency = int(cfg.get("global", {}).get("concurrency", 5))
        sem = threading.Semaphore(concurrency)

        def worker(target_srv):
            nonlocal success_count
            with sem:
                host = target_srv.get("host")
                port = target_srv.get("port", 22)
                user = target_srv.get("user", "root")
                pwd = target_srv.get("password")
                key = target_srv.get("private_key")
                name = target_srv.get("name", host)
                runner = SSHRunner(host, port, user, pwd, key, timeout=10)
                try:
                    runner.connect()
                    if action == "restart":
                        cmd = r'''
for svc in sing-box xray-argo sb-argo-router cloudflared; do
  if [ -f "/etc/systemd/system/${svc}.service" ]; then
    systemctl restart "$svc" 2>/dev/null || true
  elif [ -x "/etc/init.d/${svc}" ]; then
    rc-service "$svc" restart 2>/dev/null || "/etc/init.d/${svc}" restart 2>/dev/null || true
  fi
done
sleep 1
if systemctl is-active sing-box >/dev/null 2>&1; then echo "active";
elif command -v rc-service >/dev/null 2>&1 && rc-service sing-box status 2>/dev/null | grep -qi "started"; then echo "active";
elif [ -x /etc/init.d/sing-box ] && /etc/init.d/sing-box status 2>/dev/null | grep -qi "started"; then echo "active";
elif pidof sing-box >/dev/null 2>&1 || pgrep -f "sing-box" >/dev/null 2>&1; then echo "active";
elif [ -f /run/sing-box.pid ] && kill -0 "$(cat /run/sing-box.pid 2>/dev/null)" 2>/dev/null; then echo "active";
else rc-service sing-box status 2>/dev/null || systemctl is-active sing-box 2>/dev/null || echo "inactive"; fi
'''
                        _, out = runner.run_cmd(cmd, timeout=20)
                        status_ok = any(w in out.lower() for w in ("active", "started", "running")) or any(s.strip().isdigit() for s in out.splitlines() if s.strip())
                        append_task_log(task_id, f"[{name}] 重启完毕 (Sing-box/Xray-Argo/Router/CF): {'🟢 服务运行中' if status_ok else '🟡 状态待确认'}")
                        success_count += 1
                    elif action == "update_xray":
                        cmd = r'''
ARCH="$(uname -m)"
case "$ARCH" in x86_64) XA="64" ;; aarch64|arm64) XA="arm64-v8a" ;; armv7*) XA="arm32-v7a" ;; 386|i686) XA="32" ;; *) XA="64" ;; esac
X_URL="https://github.com/XTLS/Xray-core/releases/latest/download/Xray-linux-${XA}.zip"
TMP_DIR="$(mktemp -d /tmp/xray_upd_XXXXXX 2>/dev/null || mktemp -d)"
curl -fsSL --connect-timeout 8 -m 60 "$X_URL" -o "$TMP_DIR/xray.zip" 2>/dev/null || \
curl -fsSL --connect-timeout 8 -m 60 "https://ghproxy.net/$X_URL" -o "$TMP_DIR/xray.zip" 2>/dev/null || \
curl -fsSL --connect-timeout 8 -m 60 "https://hub.gitmirror.com/$X_URL" -o "$TMP_DIR/xray.zip" 2>/dev/null || \
wget -q -T 30 -O "$TMP_DIR/xray.zip" "$X_URL" || true
if [ -s "$TMP_DIR/xray.zip" ]; then
  if command -v unzip >/dev/null 2>&1; then
    unzip -qo "$TMP_DIR/xray.zip" xray -d "$TMP_DIR" 2>/dev/null || unzip -qo "$TMP_DIR/xray.zip" -d "$TMP_DIR" 2>/dev/null || true
  elif command -v python3 >/dev/null 2>&1; then
    python3 -c "import zipfile; z=zipfile.ZipFile('$TMP_DIR/xray.zip'); z.extract('xray', '$TMP_DIR')" 2>/dev/null || true
  fi
  if [ -f "$TMP_DIR/xray" ]; then
    mv -f "$TMP_DIR/xray" /usr/local/bin/xray-argo
    chmod +x /usr/local/bin/xray-argo
    systemctl restart xray-argo 2>/dev/null || rc-service xray-argo restart 2>/dev/null || true
    VER="$(/usr/local/bin/xray-argo version 2>/dev/null | head -n1)"
    echo "SUCCESS: $VER"
  else
    echo "FAIL: 解压 xray 二进制失败"
  fi
else
  echo "FAIL: 下载 Xray-core 失败"
fi
rm -rf "$TMP_DIR"
'''
                        _, out = runner.run_cmd(cmd, timeout=90)
                        append_task_log(task_id, f"[{name}] Xray-Argo 核心: {out.strip()[:100]}")
                        if "SUCCESS:" in out:
                            success_count += 1
                    elif action == "update_core":
                        cmd = r'''
ARCH="$(uname -m)"
case "$ARCH" in x86_64) A="amd64" ;; aarch64|arm64) A="arm64" ;; armv7*) A="armv7" ;; 386|i686) A="386" ;; *) A="amd64" ;; esac
SB_TAG="$(curl -s4m6 https://api.github.com/repos/SagerNet/sing-box/releases/latest 2>/dev/null | grep '"tag_name":' | sed -E 's/.*"([^"]+)".*/\1/' || echo "")"
if [ -z "$SB_TAG" ]; then
  SB_TAG="$(curl -sI --connect-timeout 6 https://github.com/SagerNet/sing-box/releases/latest 2>/dev/null | grep -i '^location:' | grep -oE 'v[0-9]+\.[0-9]+(\.[0-9]+)?' | head -n1 || echo "")"
fi
[ -z "$SB_TAG" ] && SB_TAG="v1.12.12"

TMP_DIR="$(mktemp -d /tmp/sb_core_XXXXXX 2>/dev/null || mktemp -d)"
SB_FILE="sing-box-${SB_TAG#v}-linux-${A}.tar.gz"
SB_URL="https://github.com/SagerNet/sing-box/releases/download/${SB_TAG}/${SB_FILE}"

curl -fsSL --connect-timeout 8 -m 60 "$SB_URL" -o "$TMP_DIR/sb.tar.gz" 2>/dev/null || \
curl -fsSL --connect-timeout 8 -m 60 "https://hub.gitmirror.com/$SB_URL" -o "$TMP_DIR/sb.tar.gz" 2>/dev/null || \
curl -fsSL --connect-timeout 8 -m 60 "https://ghproxy.net/$SB_URL" -o "$TMP_DIR/sb.tar.gz" 2>/dev/null || \
wget -q -T 30 -O "$TMP_DIR/sb.tar.gz" "$SB_URL" || true

if [ -s "$TMP_DIR/sb.tar.gz" ]; then
  tar -xzf "$TMP_DIR/sb.tar.gz" -C "$TMP_DIR"
  SB_BIN="$(find "$TMP_DIR" -type f -name "sing-box" | head -n1)"
  if [ -n "$SB_BIN" ] && ([ -x "$SB_BIN" ] || chmod +x "$SB_BIN" 2>/dev/null); then
    cp -f "$SB_BIN" /usr/local/bin/sing-box
    chmod +x /usr/local/bin/sing-box
    command -v setcap >/dev/null 2>&1 && setcap 'cap_net_bind_service,cap_net_admin=+ep' /usr/local/bin/sing-box 2>/dev/null || true
    systemctl restart sing-box 2>/dev/null || rc-service sing-box restart 2>/dev/null || true
    VER="$(/usr/local/bin/sing-box version 2>/dev/null | head -n1)"
    echo "SUCCESS: $VER"
  else
    echo "FAIL: 解压未找到 sing-box 二进制文件"
  fi
  rm -rf "$TMP_DIR"
else
  rm -rf "$TMP_DIR"
  echo "FAIL: 下载 Sing-box ($SB_TAG) 核心失败"
fi
'''
                        _, out = runner.run_cmd(cmd, timeout=90)
                        append_task_log(task_id, f"[{name}] Sing-box核心: {out.strip()[:100]}")
                        success_count += 1
                    elif action == "update_cloudflared":
                        cmd = r'''
ARCH="$(uname -m)"
case "$ARCH" in x86_64) A="amd64" ;; aarch64|arm64) A="arm64" ;; armv7*) A="arm" ;; 386|i686) A="386" ;; *) A="amd64" ;; esac
CF_URL="https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-${A}"
TMP_CF="/tmp/cf_${A}_$(date +%s)"

curl -fsSL --connect-timeout 8 -m 60 "$CF_URL" -o "$TMP_CF" 2>/dev/null || \
wget -q -T 30 -O "$TMP_CF" "$CF_URL" 2>/dev/null || \
curl -fsSL --connect-timeout 8 -m 60 "https://ghproxy.net/$CF_URL" -o "$TMP_CF" 2>/dev/null || true

if [ -s "$TMP_CF" ]; then
  chmod +x "$TMP_CF"
  if "$TMP_CF" --version >/dev/null 2>&1; then
    mv -f "$TMP_CF" /usr/local/bin/cloudflared
    chmod +x /usr/local/bin/cloudflared
    systemctl restart cloudflared 2>/dev/null || rc-service cloudflared restart 2>/dev/null || true
    VER="$(/usr/local/bin/cloudflared --version 2>/dev/null | head -n1)"
    echo "SUCCESS: $VER"
  else
    rm -f "$TMP_CF"
    echo "FAIL: cloudflared 二进制校验失败"
  fi
else
  rm -f "$TMP_CF"
  echo "FAIL: 下载 cloudflared 失败"
fi
'''
                        _, out = runner.run_cmd(cmd, timeout=90)
                        append_task_log(task_id, f"[{name}] Cloudflare隧道核心: {out.strip()[:100]}")
                        success_count += 1
                    elif action == "push_nodes":
                        g_cfg = cfg.get("global", {})
                        meta = build_server_push_meta(target_srv)
                        tag_m = (target_srv.get("tag_main") or f"{name}本机").strip()
                        tag_a = (target_srv.get("tag_argo") or f"{name}优选").strip()
                        p_url = (g_cfg.get("push_url") or "").strip()
                        p_tok = (g_cfg.get("push_token") or "").strip()
                        env_prefix = (
                            f"AUTO_INSTALL=1 PUSH_URL={shlex.quote(p_url)} PUSH_TOKEN={shlex.quote(p_tok)} "
                            f"PUSH_TAG_MAIN={shlex.quote(tag_m)} PUSH_TAG_ARGO={shlex.quote(tag_a)} "
                            f"PUSH_PROBE_ID={shlex.quote(str(meta['probe_id']))} PUSH_QUOTA_GB={shlex.quote(str(meta['quota_gb']))} "
                            f"PUSH_EXPIRE={shlex.quote(str(meta['expire']))} PUSH_VPS_ID={shlex.quote(str(meta['vps_id']))} PUSH_VPS_HOST={shlex.quote(str(meta['vps_host']))} "
                        )
                        cmd = f'''
if [ -x /usr/local/bin/sb ]; then
  {env_prefix} /usr/local/bin/sb push 2>&1
elif [ -f /usr/local/bin/sb ]; then
  {env_prefix} bash /usr/local/bin/sb push 2>&1
else
  echo "FAIL: 未找到 /usr/local/bin/sb 管理脚本"
fi
'''
                        _, out = runner.run_cmd(cmd, timeout=60)
                        out_clean = (out or "").strip()
                        meta_m = re.search(r'\[PUSH_META\]\s+ok=(\d+)\s+argo_domain=([^\s]*)\s+main_count=(\d+)', out_clean)
                        if meta_m:
                            push_ok = (meta_m.group(1) == '1')
                            pushed_argo_dom = meta_m.group(2).strip()
                        else:
                            push_ok = ("节点已成功推送" in out_clean or "推送成功" in out_clean) and ("FAIL:" not in out_clean and "推送失败" not in out_clean)
                            pushed_argo_dom = ""

                        push_msg = "推送成功" if push_ok else (out_clean.splitlines()[-1][:120] if out_clean else "推送失败")
                        cached_ndata = None
                        if not push_ok and p_url:
                            append_task_log(task_id, f"[{name}] VPS 直推失败，自动切换【面板中转推送】...")
                            rel_ok, rel_msg, rel_data = relay_push_server_nodes(target_srv, g_cfg, runner=runner)
                            cached_ndata = rel_data
                            if rel_ok:
                                push_ok = True
                                push_msg = rel_msg
                                if rel_data and (rel_data.get("argo") or {}).get("domain"):
                                    pushed_argo_dom = rel_data["argo"]["domain"]
                            else:
                                push_msg = f"直推失败且中转失败: {rel_msg}"

                        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                        with config_lock:
                            cur_cfg = load_config()
                            for srv_item in cur_cfg.get("servers", []):
                                if str(srv_item.get("id")) == str(target_srv.get("id")):
                                    srv_item["last_push_at"] = now_str
                                    srv_item["last_push_status"] = "success" if push_ok else "error"
                                    srv_item["last_push_msg"] = push_msg
                                    if cached_ndata:
                                        srv_item["cached_nodes_data"] = cached_ndata
                                    if pushed_argo_dom and srv_item.get("argo_mode") == "quick":
                                        srv_item["argo_domain"] = pushed_argo_dom
                                    break
                            save_config_unlocked(cur_cfg)
                        append_task_log(task_id, f"[{name}] 同步节点 ({'成功' if push_ok else '失败'}): {push_msg[:120]}")
                        if push_ok:
                            success_count += 1
                    elif action == "update_script":
                        g_cfg = cfg.get("global", {})
                        script_url = g_cfg.get("install_script_url", "https://raw.githubusercontent.com/kzhx666/sb-install-plus/main/install.sh")
                        has_priv_token = bool(
                            (g_cfg.get("install_script_token") or os.environ.get("GITHUB_SCRIPT_TOKEN") or os.environ.get("INSTALL_SCRIPT_TOKEN") or "").strip()
                        )
                        ok_dl, body_or_err, dl_meta = fetch_install_script_on_panel(g_cfg)
                        remote_sh = f"/tmp/sb_refresh_{uuid.uuid4().hex[:8]}.sh"
                        q_rsh = shlex.quote(remote_sh)
                        if ok_dl:
                            via = runner.upload_text(remote_sh, body_or_err, mode=0o700, timeout=45)
                            cmd = f"/bin/bash {q_rsh} --refresh-sb 2>&1; RC=$?; rm -f {q_rsh}; exit $RC"
                            rc, out = runner.run_cmd(cmd, timeout=30)
                            append_task_log(task_id, f"[{name}] 运维脚本更新 ({via}): {out.strip()[:120]}")
                            if rc == 0:
                                success_count += 1
                        elif has_priv_token or script_url.lower() == "local" or script_url.lower().startswith("file://"):
                            append_task_log(task_id, f"[{name}] 失败: 面板拉取私有脚本异常 ({body_or_err})")
                        else:
                            ts = int(time.time())
                            q_url = shlex.quote(script_url)
                            cmd = f'''
URL={q_url}
TMP_SH={q_rsh}
curl -fsSL --connect-timeout 8 -m 30 "${{URL}}?t={ts}" -o "$TMP_SH" 2>/dev/null || \\
curl -fsSL --connect-timeout 8 -m 30 "$URL" -o "$TMP_SH" 2>/dev/null || \\
wget -q -T 20 -O "$TMP_SH" "$URL" 2>/dev/null || \\
curl -fsSL --connect-timeout 8 -m 30 "https://fastly.jsdelivr.net/gh/kzhx666/sb-install-plus@main/install.sh" -o "$TMP_SH" 2>/dev/null || true
if [ -s "$TMP_SH" ] && grep -q "Sing-box" "$TMP_SH" 2>/dev/null; then
  /bin/bash "$TMP_SH" --refresh-sb 2>&1
  rm -f "$TMP_SH"
else
  rm -f "$TMP_SH"
  echo "FAIL: 获取最新安装脚本失败"
fi
'''
                            _, out = runner.run_cmd(cmd, timeout=30)
                            append_task_log(task_id, f"[{name}] 运维脚本更新: {out.strip()[:120]}")
                            if "FAIL:" not in out:
                                success_count += 1
                    elif action == "reapply_bbr":
                        cmd = r'''
modprobe tcp_bbr3 2>/dev/null || true
modprobe tcp_bbr 2>/dev/null || true
AVAIL="$(sysctl -n net.ipv4.tcp_available_congestion_control 2>/dev/null || cat /proc/sys/net/ipv4/tcp_available_congestion_control 2>/dev/null || echo '')"
TARGET="bbr"
if echo "$AVAIL" | grep -qw "bbr3"; then TARGET="bbr3"; fi
sysctl -w net.core.default_qdisc=fq >/dev/null 2>&1 || true
sysctl -w net.ipv4.tcp_congestion_control=${TARGET} >/dev/null 2>&1 || true
echo "BBR: $(sysctl -n net.ipv4.tcp_congestion_control 2>/dev/null)+$(sysctl -n net.core.default_qdisc 2>/dev/null)"
'''
                        _, out = runner.run_cmd(cmd, timeout=15)
                        append_task_log(task_id, f"[{name}] {out.strip()}")
                        success_count += 1
                    elif action == "uninstall":
                        cmd = r'''
# 1. 停止并禁用所有相关服务
systemctl stop sing-box 2>/dev/null || true
systemctl disable sing-box 2>/dev/null || true
rc-service sing-box stop 2>/dev/null || true
rc-update del sing-box default 2>/dev/null || true

systemctl stop cloudflared 2>/dev/null || true
systemctl disable cloudflared 2>/dev/null || true
rc-service cloudflared stop 2>/dev/null || true
rc-update del cloudflared default 2>/dev/null || true
if command -v cloudflared >/dev/null 2>&1; then
  cloudflared service uninstall >/dev/null 2>&1 || true
fi

systemctl stop xray-argo sb-argo-router sb-hop.service sb-guard.timer sb-guard.service 2>/dev/null || true
systemctl disable xray-argo sb-argo-router sb-hop.service sb-guard.timer sb-guard.service 2>/dev/null || true
rc-service xray-argo stop 2>/dev/null || true
rc-update del xray-argo default 2>/dev/null || true
rc-service sb-argo-router stop 2>/dev/null || true
rc-update del sb-argo-router default 2>/dev/null || true

pkill -9 -f sing-box 2>/dev/null || true
pkill -9 -f cloudflared 2>/dev/null || true
pkill -9 -f xray-argo 2>/dev/null || true
pkill -9 -f sb-argo-router.py 2>/dev/null || true

# 2. 清理系统服务单元文件
rm -f /etc/systemd/system/sing-box.service* 2>/dev/null || true
rm -rf /etc/systemd/system/sing-box.service.d 2>/dev/null || true
rm -f /etc/systemd/system/cloudflared.service* 2>/dev/null || true
rm -rf /etc/systemd/system/cloudflared.service.d 2>/dev/null || true
rm -f /etc/systemd/system/xray-argo.service* /etc/systemd/system/sb-argo-router.service* 2>/dev/null || true
rm -f /etc/systemd/system/sb-hop.service* /etc/systemd/system/sb-guard.service /etc/systemd/system/sb-guard.timer 2>/dev/null || true
rm -f /etc/init.d/sing-box /etc/init.d/cloudflared /etc/init.d/xray-argo /etc/init.d/sb-argo-router 2>/dev/null || true

if command -v systemctl >/dev/null 2>&1; then
  systemctl daemon-reload 2>/dev/null || true
  systemctl reset-failed 2>/dev/null || true
fi

# 3. 删除二进制可执行文件与快捷脚本
rm -f /usr/local/bin/sing-box /usr/bin/sing-box 2>/dev/null || true
rm -f /usr/local/bin/sb /usr/bin/sb 2>/dev/null || true
rm -f /usr/local/bin/sb-hop.sh /usr/local/bin/sb-selfcheck.sh /usr/local/bin/sb-argo-watch.sh /usr/local/bin/sb-argo-router.py /usr/local/bin/sb-guard.sh 2>/dev/null || true
rm -f /usr/local/bin/cloudflared /usr/bin/cloudflared 2>/dev/null || true
rm -f /usr/local/bin/xray-argo /usr/local/bin/xray 2>/dev/null || true

# 4. 删除配置文件、状态文件、证书、日志与临时缓存
rm -rf /etc/sing-box 2>/dev/null || true
rm -rf /etc/cloudflared 2>/dev/null || true
rm -rf /var/log/sing-box* /var/log/cloudflared-argo.log 2>/dev/null || true
rm -rf /tmp/sb* /tmp/sing-box* /tmp/cloudflared* /tmp/xray* 2>/dev/null || true

# 5. 清理 Crontab 计划任务残留
if command -v crontab >/dev/null 2>&1; then
  crontab -l 2>/dev/null | grep -v 'sing-box' | grep -v 'sb-' | grep -v 'cloudflared' | grep -v 'xray-argo' | crontab - 2>/dev/null || true
fi

# 6. 清理 iptables / ip6tables 端口跳跃规则与链
if command -v iptables >/dev/null 2>&1; then
  iptables -t nat -D PREROUTING -p udp -j SB_HOP 2>/dev/null || true
  iptables -t nat -D PREROUTING -p udp -j SB_HOP 2>/dev/null || true
  iptables -t nat -F SB_HOP 2>/dev/null || true
  iptables -t nat -X SB_HOP 2>/dev/null || true
fi
if command -v ip6tables >/dev/null 2>&1; then
  ip6tables -t nat -D PREROUTING -p udp -j SB_HOP6 2>/dev/null || true
  ip6tables -t nat -D PREROUTING -p udp -j SB_HOP6 2>/dev/null || true
  ip6tables -t nat -F SB_HOP6 2>/dev/null || true
  ip6tables -t nat -X SB_HOP6 2>/dev/null || true
fi

rm -f /etc/sysctl.d/99-singbox-speed.conf 2>/dev/null || true
sysctl -p 2>/dev/null || true
echo "UNINSTALLED_OK"
'''
                        runner.run_cmd(cmd, timeout=30)
                        append_task_log(task_id, f"[{name}] Sing-box、Argo 隧道、证书与所有关联配置已彻底清理卸载完毕！")

                        # 同步通知节点管理平台注销并清理已推送的订阅源
                        cur_cfg = load_config()
                        g_cfg = cur_cfg.get("global", {})
                        p_url = (g_cfg.get("push_url") or "").strip().rstrip('/')
                        p_tok = (g_cfg.get("push_token") or "").strip()
                        if p_url and REQUESTS_AVAILABLE:
                            try:
                                tags_to_clean = list(dict.fromkeys([
                                    t for t in [
                                        target_srv.get("tag_main", "").strip(),
                                        target_srv.get("tag_argo", "").strip(),
                                        f"{name}本机",
                                        f"{name}优选",
                                        name
                                    ] if t
                                ]))
                                headers = {"Authorization": f"Bearer {p_tok}"} if p_tok else {}
                                requests.post(
                                    f"{p_url}/api/delete_pushed_nodes",
                                    json={"tags": tags_to_clean, "token": p_tok},
                                    headers=headers,
                                    timeout=5
                                )
                                append_task_log(task_id, f"[{name}] 已向节点管理平台同步清理订阅源: {', '.join(tags_to_clean)}")
                            except Exception as ex_del:
                                append_task_log(task_id, f"[{name}] 提示: 向节点管理平台请求清理订阅源 (可忽略): {ex_del}")

                        success_count += 1
                        with config_lock:
                            cur = load_config()
                            for s in cur.get("servers", []):
                                if s.get("id") == target_srv.get("id"):
                                    s["status"] = "idle"
                                    s["last_check_result"] = {}
                                    s["last_deployed"] = "已彻底卸载"
                                    break
                            save_config_unlocked(cur)
                except Exception as e:
                    append_task_log(task_id, f"[{name}] 执行失败: {str(e)}")
                finally:
                    runner.close()

        threads = []
        for s in targets:
            th = threading.Thread(target=worker, args=(s,), daemon=True)
            threads.append(th)
            th.start()

        for th in threads:
            th.join()

        finish_task(task_id, success=True)
        append_task_log(task_id, f"[{action_desc}] 全部执行完毕！成功完成: {success_count}/{len(targets)} 台", progress=100)

    t = threading.Thread(target=run_ops, daemon=True)
    t.start()
    return jsonify({"success": True, "task_id": task_id})

# ------------------------------------------------------------------------------
# Routes: Reorder Servers & Custom Shell Command Execution
# ------------------------------------------------------------------------------
@app.route('/api/servers/reorder', methods=['POST'])
def reorder_servers():
    """Update order of servers in config.json to match user-defined drag-and-drop order."""
    data = request.get_json() or {}
    new_ids = data.get("server_ids", [])
    if not isinstance(new_ids, list):
        return jsonify({"success": False, "message": "参数格式错误"}), 400

    with config_lock:
        cfg = load_config()
        id_map = {str(s.get("id")): s for s in cfg.get("servers", [])}
        reordered = []
        for sid in new_ids:
            sid_str = str(sid)
            if sid_str in id_map:
                reordered.append(id_map.pop(sid_str))
        # Keep any remaining servers not explicitly in new_ids at the end
        for remaining in id_map.values():
            reordered.append(remaining)

        cfg["servers"] = reordered
        save_config_unlocked(cfg)

    return jsonify({"success": True, "message": "VPS 排序已更新保存"})

WARP_REMOTE = "set -u\nexport PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin\nMAX_TRY=${WARP_MAX_TRY:-10}\n\nWARP_LOG_FILE=${WARP_LOG_FILE:-/tmp/.warp_log}\n: > \"$WARP_LOG_FILE\" 2>/dev/null || true\nexec >> \"$WARP_LOG_FILE\" 2>&1\n\n# === \u5206\u6d41\u6a21\u5f0f\uff1aWARP \u53ea\u505a sing-box \u51fa\u7ad9\uff0c\u9001\u4e2d\u5e73\u53f0\u8d70 WARP\uff0c\u5176\u4f59\u8d70\u539f\u751f ===\n# \u53ea\u8ba9 Google \u7cfb + AI \u8d70 WARP\uff08\u7cbe\u51c6\u6863\uff09\u3002\u8981\u52a0\u6d41\u5a92\u4f53\uff0c\u5728 sb_add \u7684\u57df\u540d\u6e05\u5355\u91cc\u52a0\u3002\n\n# --- 0. WireGuard \u5de5\u5177 ---\nif ! command -v wg-quick >/dev/null 2>&1; then\n  echo \"STEP0: \u5b89\u88c5 WireGuard \u5de5\u5177...\"\n  if command -v apt-get >/dev/null 2>&1; then apt-get update -qq >/dev/null 2>&1; apt-get install -y -qq wireguard >/dev/null 2>&1\n  elif command -v yum >/dev/null 2>&1; then yum install -y -q wireguard-tools >/dev/null 2>&1\n  elif command -v dnf >/dev/null 2>&1; then dnf install -y -q wireguard-tools >/dev/null 2>&1\n  elif command -v apk >/dev/null 2>&1; then apk add --no-cache wireguard-tools >/dev/null 2>&1; fi\n  command -v wg-quick >/dev/null 2>&1 || { echo \"FAIL: WireGuard \u5de5\u5177\u5b89\u88c5\u5931\u8d25\"; exit 1; }\nfi\n\nWARP_CONF=/etc/wireguard/warp.conf\nPUB=\"bmXOC+F1FxEMF9dyiK2H5/1SUtzH0JuVo51h2wPfgyo=\"\nEP_POOL=\"162.159.192.1 162.159.193.1 162.159.195.1 188.114.96.1 188.114.97.1 162.159.192.8\"\nEP_IDX=0\nEP=\"162.159.192.1\"; EPPORT=2408\nWARP_SRC=172.16.0.2\n\n# sing-box \u5206\u6d41\u914d\u7f6e\u6ce8\u5165\u811a\u672c\uff08\u72ec\u7acb\u6587\u4ef6\uff0c\u5e42\u7b49\uff09\nwrite_sbinject(){\n  cat > /etc/wireguard/sb_warpsplit_inject.py <<'PYEOF'\nimport json, shutil, sys\nCFG=\"/etc/sing-box/config.json\"\nDOMAIN_SUFFIX = [\n  \"google.com\",\"google.ad\",\"google.ae\",\"google.com.hk\",\"google.cn\",\n  \"youtube.com\",\"youtu.be\",\"ytimg.com\",\"googlevideo.com\",\"gstatic.com\",\n  \"googleapis.com\",\"googleusercontent.com\",\"googledrive.com\",\"googlemail.com\",\n  \"gmail.com\",\"blogger.com\",\"blogspot.com\",\"googleplay.com\",\"gvt1.com\",\n  \"gemini.google.com\",\"notebooklm.google.com\",\"bard.google.com\",\n  \"openai.com\",\"chatgpt.com\",\"claude.ai\",\"anthropic.com\",\n  \"perplexity.ai\",\"cursor.com\",\"gemini.googleapis.com\",\n]\nDOMAIN_KEYWORD = [\"google\",\"youtube\",\"gemini\",\"notebooklm\",\"openai\",\"chatgpt\",\"claude\"]\ntry:\n  c=json.load(open(CFG,encoding=\"utf-8\"))\nexcept Exception as e:\n  print(\"SB_INJECT_FAIL: \u8bfb\u53d6\u914d\u7f6e\u5931\u8d25 %s\"%e); sys.exit(1)\nshutil.copy2(CFG, CFG+\".bak.warpsplit\")\nouts=c.setdefault(\"outbounds\",[])\nwo=None\nfor o in outs:\n  if o.get(\"tag\")==\"warp-out\": wo=o; break\nif wo is None:\n  wo={\"type\":\"direct\",\"tag\":\"warp-out\"}; outs.append(wo)\nimport re\n_wc=open(\"/etc/wireguard/warp.conf\").read() if __import__(\"os\").path.exists(\"/etc/wireguard/warp.conf\") else \"\"\n_m=re.search(r\"Address\\s*=\\s*(\\d+\\.\\d+\\.\\d+\\.\\d+)/\",_wc)\n_src=_m.group(1) if _m else \"172.16.0.2\"\nwo[\"type\"]=\"direct\"; wo[\"inet4_bind_address\"]=_src; wo[\"bind_interface\"]=\"warp\"\nprint(\"SB_BIND_SRC=\"+_src)\nroute=c.setdefault(\"route\",{}); rules=route.setdefault(\"rules\",[])\ndef isw(r): return \"google.com\" in (r.get(\"domain_suffix\") or [])\nrules=[r for r in rules if not isw(r)]\nrules.insert(0,{\"domain_suffix\":DOMAIN_SUFFIX,\"domain_keyword\":DOMAIN_KEYWORD,\"outbound\":\"warp-out\"})\nroute[\"rules\"]=rules\ntry:\n  json.dump(c,open(CFG,\"w\",encoding=\"utf-8\"),ensure_ascii=False,indent=2)\nexcept Exception as e:\n  print(\"SB_INJECT_FAIL: \u5199\u5165\u5931\u8d25 %s\"%e); sys.exit(1)\nprint(\"SB_INJECT_OK\")\nPYEOF\n  chmod +x /etc/wireguard/sb_warpsplit_inject.py\n}\n\n# \u8def\u7531\u7ba1\u7406\uff1a\u53ea\u7ed9 warp \u6e90 IP \u52a0\u7b56\u7565\u8def\u7531\uff0c\u4e0d\u63a5\u7ba1\u5168\u5c40\uff1b\u770b\u95e8\u72d7\u63a2\u6d4b warp \u63a5\u53e3\u672c\u8eab\nwrite_helper(){\n  cat > /etc/wireguard/ts-coexist.sh <<'TSEOF'\n#!/usr/bin/env bash\nWARP_TABLE=51820\ncase \"${1:-}\" in\n  start)\n    # \u6e05\u6389\u65e7\u5168\u5c40\u515c\u5e95\u89c4\u5219\uff08\u5206\u6d41\u6a21\u5f0f\u4e0d\u8981\u5168\u5c40\u63a5\u7ba1\uff09\n    ip rule del lookup \"$WARP_TABLE\" priority 10000 2>/dev/null || true\n    # \u53ea\u8ba9 warp \u6e90 IP \u7684\u6d41\u91cf\u67e5 51820 \u8868\uff08sing-box warp-out \u7ed1 172.16.0.2 \u547d\u4e2d\uff09\n    WSRC=$(ip -4 addr show dev warp 2>/dev/null | awk '/inet /{print $2}' | cut -d/ -f1)\n    [ -z \"$WSRC\" ] && WSRC=172.16.0.2\n    ip rule show | grep -q \"from $WSRC lookup 51820\" || ip rule add from \"$WSRC\" lookup 51820 priority 99 2>/dev/null\n    for r in 1 2 3 4 5; do ip link show warp >/dev/null 2>&1 && break; sleep 1; done\n    if ! ip route show table \"$WARP_TABLE\" 2>/dev/null | grep -q default; then\n      ip route add default dev warp table \"$WARP_TABLE\" 2>/dev/null || true\n    fi\n    sysctl -w net.ipv4.conf.all.rp_filter=2 >/dev/null 2>&1\n    pkill -f '/etc/wireguard/warp-watchdog.sh' 2>/dev/null || true\n    sleep 1\n    rm -f /run/warp-watchdog-fails 2>/dev/null || true\n    nohup /etc/wireguard/warp-watchdog.sh >/dev/null 2>&1 &\n    ;;\n  stop)\n    WSRC=$(ip -4 addr show dev warp 2>/dev/null | awk '/inet /{print $2}' | cut -d/ -f1); [ -z \"$WSRC\" ] && WSRC=172.16.0.2\n    ip rule del from \"$WSRC\" lookup 51820 priority 99 2>/dev/null || true\n    ip rule del lookup \"$WARP_TABLE\" priority 10000 2>/dev/null || true\n    ip route del default dev warp table \"$WARP_TABLE\" 2>/dev/null || true\n    ;;\nesac\nTSEOF\n  chmod +x /etc/wireguard/ts-coexist.sh\n  cat > /etc/wireguard/warp-watchdog.sh <<'WDEOF'\n#!/usr/bin/env bash\nSTATE=/run/warp-watchdog-fails\necho 0 > \"$STATE\" 2>/dev/null || true\nwhile true; do\n  wg show warp >/dev/null 2>&1 || { sleep 30; continue; }\n  if curl -4 -s -m 8 --interface warp https://www.cloudflare.com/cdn-cgi/trace 2>/dev/null | grep -q \"^warp=on\"; then\n    echo 0 > \"$STATE\"\n  else\n    N=$(cat \"$STATE\" 2>/dev/null || echo 0); N=$((N+1)); echo \"$N\" > \"$STATE\"\n    [ \"$N\" -ge 8 ] && { wg-quick down warp >/dev/null 2>&1; rm -f \"$STATE\"; exit 0; }\n  fi\n  sleep 30\ndone\nWDEOF\n  chmod +x /etc/wireguard/warp-watchdog.sh\n}\n\n# \u6ce8\u5165 sing-box \u5206\u6d41\uff08\u91cd\u542f sing-box\uff09\napply_singbox_split(){\n  [ -f /etc/sing-box/config.json ] || { echo \"  \u672a\u627e\u5230 sing-box \u914d\u7f6e\uff0c\u8df3\u8fc7\u6ce8\u5165\"; return 0; }\n  write_sbinject\n  local R=$(python3 /etc/wireguard/sb_warpsplit_inject.py 2>&1)\n  echo \"  $R\"\n  echo \"$R\" | grep -q SB_INJECT_OK || return 1\n  if command -v sing-box >/dev/null 2>&1 && sing-box check -c /etc/sing-box/config.json >/dev/null 2>&1; then\n    systemctl restart sing-box >/dev/null 2>&1 && echo \"  sing-box \u5206\u6d41\u5df2\u751f\u6548\" || echo \"  \u8b66\u544a: sing-box \u91cd\u542f\u5931\u8d25\"\n  else\n    echo \"  \u8b66\u544a: sing-box \u914d\u7f6e\u6821\u9a8c\u5931\u8d25\uff0c\u5df2\u4fdd\u7559\u5907\u4efd .bak.warpsplit\"\n    cp /etc/sing-box/config.json.bak.warpsplit /etc/sing-box/config.json 2>/dev/null\n    return 1\n  fi\n  return 0\n}\n\nregister_new(){\n  local KEYFILE=/tmp/wg_key_$$.der\n  openssl genpkey -algorithm X25519 -outform DER -out \"$KEYFILE\" 2>/dev/null\n  local KEY=$(tail -c 32 \"$KEYFILE\" | base64 -w0)\n  local PUBK=$(openssl pkey -inform DER -in \"$KEYFILE\" -pubout -outform DER 2>/dev/null | tail -c 32 | base64 -w0)\n  rm -f \"$KEYFILE\"\n  local REQ=\"{\\\"key\\\":\\\"${PUBK}\\\",\\\"install_id\\\":\\\"\\\",\\\"fcm_token\\\":\\\"\\\",\\\"tos\\\":\\\"$(date -u +%Y-%m-%dT%H:%M:%S.000Z)\\\",\\\"model\\\":\\\"PC\\\",\\\"locale\\\":\\\"en_US\\\"}\"\n  local REG=\"\"\n  for VER in v0a3371 v0a884 v0a1328; do\n    REG=$(curl -s -X POST -H 'Content-Type: application/json' -H 'User-Agent: okhttp/3.12.1' -d \"$REQ\" \"https://api.cloudflareclient.com/${VER}/reg\" 2>/dev/null)\n    echo \"$REG\" | grep -q '\"config\"' && break\n  done\n  echo \"$REG\" | grep -q '\"config\"' || return 1\n  local A=$(echo \"$REG\" | jq -r '.result.config.interface.addresses.v4 // \"172.16.0.2\"' 2>/dev/null)\n  local AAAA=$(echo \"$REG\" | jq -r '.result.config.interface.addresses.v6 // empty' 2>/dev/null)\n  [ \"$AAAA\" = \"null\" ] && AAAA=\"\"\n  local POOL_ARR=($EP_POOL)\n  EP=\"${POOL_ARR[$((EP_IDX % ${#POOL_ARR[@]}))]}\"; EPPORT=2408; EP_IDX=$((EP_IDX+1))\n  echo \"  endpoint=$EP:$EPPORT\"\n  write_helper\n  printf '[Interface]\\nPrivateKey = %s\\nAddress = %s/32\\nTable = off\\nPostUp = /etc/wireguard/ts-coexist.sh start\\nPreDown = /etc/wireguard/ts-coexist.sh stop\\n' \"$KEY\" \"$A\" > \"$WARP_CONF\"\n  [ -n \"$AAAA\" ] && printf 'Address = %s/128\\n' \"$AAAA\" >> \"$WARP_CONF\"\n  printf '[Peer]\\nPublicKey = %s\\nAllowedIPs = 0.0.0.0/0\\nEndpoint = %s:%s\\nPersistentKeepalive = 25\\n' \"$PUB\" \"$EP\" \"$EPPORT\" >> \"$WARP_CONF\"\n  return 0\n}\n\nensure_table_off(){\n  write_helper\n  [ -f \"$WARP_CONF\" ] || return 1\n  grep -q '^Table = off' \"$WARP_CONF\" || sed -i '/^\\[Interface\\]/a Table = off' \"$WARP_CONF\"\n  grep -q 'ts-coexist.sh start' \"$WARP_CONF\" || sed -i '/^\\[Interface\\]/a PostUp = /etc/wireguard/ts-coexist.sh start\\nPreDown = /etc/wireguard/ts-coexist.sh stop' \"$WARP_CONF\"\n  sed -i '/^DNS = /d' \"$WARP_CONF\"\n  grep -qE '^PrivateKey = [A-Za-z0-9+/=]{40,}' \"$WARP_CONF\" || return 1\n  return 0\n}\n\n# \u9001\u4e2d\u68c0\u6d4b\uff1a\u7ed1 warp \u63a5\u53e3\u6d4b\uff08\u5206\u6d41\u6a21\u5f0f\u4e0b\u7cfb\u7edf\u9ed8\u8ba4\u8d70\u539f\u751f\uff0c\u5fc5\u987b\u7ed1\u63a5\u53e3\uff09\ncheck_sent(){\n  local G=$(curl -4 -s -m 12 --interface warp -o /dev/null -w '%{redirect_url}' https://www.google.com/ 2>/dev/null)\n  local GM=$(curl -4 -s -m 12 --interface warp -A 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X)' -o /dev/null -w '%{redirect_url}' https://www.google.com/ 2>/dev/null)\n  local NB=$(curl -4 -sL -m 15 --interface warp -o /dev/null -w '%{url_effective}' https://notebooklm.google.com/ 2>/dev/null)\n  local Y=$(curl -4 -sL -m 15 --interface warp 'https://www.youtube.com/red?hl=en' 2>/dev/null | grep -io 'not available in your country' | head -1)\n  local HITS=0\n  echo \"$G\"  | grep -qiE 'google\\.com\\.hk|google\\.cn' && echo \"$G\" | grep -qi 'hkredirect' && HITS=$((HITS+1))\n  echo \"$GM\" | grep -qiE 'google\\.cn|google\\.com\\.hk' && HITS=$((HITS+1))\n  echo \"$NB\" | grep -q 'location=unsupported' && HITS=$((HITS+1))\n  [ -n \"$Y\" ] && HITS=$((HITS+1))\n  SENT_HITS=$HITS\n  [ \"$HITS\" -ge 1 ] && return 1\n  return 0\n}\n\nHAS_VALID=0\nif [ -f \"$WARP_CONF\" ] && grep -qE '^PrivateKey = [A-Za-z0-9+/=]{40,}' \"$WARP_CONF\"; then HAS_VALID=1; fi\n\nSUCCESS=0; CLEAN_IP=\"\"; SENT_HITS=0\nfor i in $(seq 1 \"$MAX_TRY\"); do\n  echo \"FLUSH[$i/$MAX_TRY]: \u51c6\u5907 WARP \u51fa\u53e3...\"\n  wg-quick down warp >/dev/null 2>&1 || true\n  if [ \"$HAS_VALID\" -eq 1 ] && [ \"$i\" -eq 1 ]; then\n    ensure_table_off || { echo \"FLUSH[$i]: \u590d\u7528\u914d\u7f6e\u6539\u9020\u5931\u8d25\"; HAS_VALID=0; continue; }\n    echo \"FLUSH[$i]: \u590d\u7528\u5df2\u6709 WARP \u51ed\u636e\"\n  else\n    register_new || { echo \"FLUSH[$i]: \u6ce8\u518c\u5931\u8d25\"; sleep 2; continue; }\n    HAS_VALID=0\n  fi\n  wg-quick up warp 2>&1; echo \"[up\u9000\u51fa\u7801=$?]\"; wg show warp >/dev/null 2>&1 || { echo \"FLUSH[$i]: \u542f\u52a8\u5931\u8d25(\u63a5\u53e3\u672a\u5efa)\"; sleep 2; continue; }\n  # \u7ed1\u63a5\u53e3\u6d4b\u51fa\u53e3\uff08\u5206\u6d41\u6a21\u5f0f\u4e0b\u5fc5\u987b\u7ed1\u63a5\u53e3\uff09\n  CURLIP=\"\"\n  for w in 1 2 3 4 5 6; do\n    CURLIP=$(curl -4 -s -m 6 --interface warp https://api.ipify.org 2>/dev/null)\n    echo \"$CURLIP\" | grep -qE '^(104\\.28|104\\.27|104\\.26|172\\.16|188\\.114)' && break\n    echo \"  \u7b49\u5f85\u63e1\u624b ${w}/6 ...\"\n    sleep 3\n  done\n  if ! echo \"$CURLIP\" | grep -qE '^(104\\.28|104\\.27|104\\.26|172\\.16|188\\.114)'; then\n    POOL_EP=($EP_POOL)\n    for pe in \"${POOL_EP[@]}\"; do\n      [ \"$pe\" = \"$EP\" ] && continue\n      wg set warp peer \"$PUB\" endpoint \"${pe}:2408\" 2>/dev/null\n      echo \"  \u5207\u6362 endpoint \u2192 ${pe}:2408\"\n      for w in 1 2 3 4; do\n        CURLIP=$(curl -4 -s -m 6 --interface warp https://api.ipify.org 2>/dev/null)\n        echo \"$CURLIP\" | grep -qE '^(104\\.28|104\\.27|104\\.26|172\\.16|188\\.114)' && break\n        sleep 2\n      done\n      echo \"$CURLIP\" | grep -qE '^(104\\.28|104\\.27|104\\.26|172\\.16|188\\.114)' && break\n    done\n  fi\n  if ! echo \"$CURLIP\" | grep -qE '^(104\\.28|104\\.27|104\\.26|172\\.16|188\\.114)'; then\n    echo \"FLUSH[$i]: WARP\u672a\u901a(\u51fa\u53e3=${CURLIP:-\u7a7a})\"; sleep 2; continue\n  fi\n  check_sent\n  echo \"FLUSH[$i]: \u51fa\u53e3=${CURLIP} \u9001\u4e2d\u547d\u4e2d=${SENT_HITS}/4\"\n  if [ \"$SENT_HITS\" -eq 0 ] && [ -n \"$CURLIP\" ]; then SUCCESS=1; CLEAN_IP=\"$CURLIP\"; break; fi\n  HAS_VALID=0\n  sleep 2\ndone\n\nif [ \"$SUCCESS\" -ne 1 ]; then\n  echo \"FAIL: \u5237 ${MAX_TRY} \u6b21\u672a\u83b7\u5e72\u51c0 WARP IP\uff08\u6700\u540e ${SENT_HITS}/4\uff09\uff0c\u5df2\u505c\u6b62\"\n  wg-quick down warp >/dev/null 2>&1 || true\n  echo \"FAIL|\u5237 ${MAX_TRY} \u6b21\u672a\u83b7\u5e72\u51c0 WARP IP\uff08\u6700\u540e ${SENT_HITS}/4\uff09\" > \"${WARP_RESULT_FILE:-/tmp/.warp_result}\"\n  exit 1\nfi\n\n# \u6ce8\u5165 sing-box \u5206\u6d41\uff08\u5931\u8d25\u5219\u6574\u4f53\u5931\u8d25\u56de\u9000\uff0c\u907f\u514d\u7559\u4e0b WARP \u63a5\u53e3\u4f46\u6ca1\u5206\u6d41\u7684\u534a\u540a\u5b50\u72b6\u6001\uff09\napply_singbox_split || {\n  echo \"FAIL: sing-box \u5206\u6d41\u6ce8\u5165\u5931\u8d25\"\n  echo \"FAIL|sing-box \u5206\u6d41\u6ce8\u5165\u5931\u8d25\" > \"${WARP_RESULT_FILE:-/tmp/.warp_result}\"\n  exit 1\n}\n\nTRACE=$(curl -4 -s -m 10 --interface warp https://www.cloudflare.com/cdn-cgi/trace 2>/dev/null | grep '^warp=' | head -1)\nRULECHK=$(ip rule show | grep -c 'from 172.16.0.2 lookup 51820')\nif command -v systemctl >/dev/null 2>&1; then\n  systemctl enable wg-quick@warp.service >/dev/null 2>&1\nfi\necho \"RESULT|WARP_IP=${CLEAN_IP}|TRACE=${TRACE}|SPLIT_RULE=${RULECHK}|MODE=split|FLUSH_OK\" > \"${WARP_RESULT_FILE:-/tmp/.warp_result}\"\n"

WARP_UNINSTALL = 'set -u\nexport PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin\nWARP_LOG_FILE=${WARP_LOG_FILE:-/tmp/.warp_log}\n: > "$WARP_LOG_FILE" 2>/dev/null || true\nexec >> "$WARP_LOG_FILE" 2>&1\n\necho "=== 开始卸载 WARP 分流 ==="\n\n# 1. 停看门狗\npkill -f \'/etc/wireguard/warp-watchdog.sh\' 2>/dev/null || true\nrm -f /run/warp-watchdog-fails 2>/dev/null || true\necho "1/6 看门狗已停止"\n\n# 2. 关闭 WARP 接口（会触发 PreDown 清路由）\nif command -v wg-quick >/dev/null 2>&1; then\n  wg-quick down warp >/dev/null 2>&1 || true\nfi\necho "2/6 WARP 接口已关闭"\n\n# 3. 兜底清理策略路由\nip rule del from 172.16.0.2 lookup 51820 priority 99 2>/dev/null || true\nip rule del lookup 51820 priority 10000 2>/dev/null || true\nip route del default dev warp table 51820 2>/dev/null || true\necho "3/6 策略路由已清理"\n\n# 4. 从 sing-box 移除 warp-out 出站 + 分流规则（校验失败回滚）\nif [ -f /etc/sing-box/config.json ]; then\npython3 - <<\'PYEOF\'\nimport json, shutil\nCFG="/etc/sing-box/config.json"\nc=json.load(open(CFG,encoding="utf-8"))\nshutil.copy2(CFG, CFG+".bak.warp-uninstall")\nc["outbounds"]=[o for o in c.get("outbounds",[]) if o.get("tag")!="warp-out"]\nroute=c.setdefault("route",{})\nroute["rules"]=[r for r in route.get("rules",[]) if "google.com" not in (r.get("domain_suffix") or [])]\njson.dump(c,open(CFG,"w",encoding="utf-8"),ensure_ascii=False,indent=2)\nprint("SB_REMOVE_OK")\nPYEOF\n  if command -v sing-box >/dev/null 2>&1 && sing-box check -c /etc/sing-box/config.json >/dev/null 2>&1; then\n    systemctl restart sing-box >/dev/null 2>&1 && echo "4/6 sing-box 分流已移除并重启" || echo "4/6 警告: sing-box 重启失败"\n  else\n    cp /etc/sing-box/config.json.bak.warp-uninstall /etc/sing-box/config.json 2>/dev/null || true\n    echo "4/6 警告: sing-box 移除校验失败,已恢复备份"\n  fi\nelse\n  echo "4/6 无 sing-box 配置,跳过"\nfi\n\n# 5. 删除配置文件 + 关闭开机自启\nrm -f /etc/wireguard/warp.conf /etc/wireguard/ts-coexist.sh /etc/wireguard/warp-watchdog.sh /etc/wireguard/sb_warpsplit_inject.py\nif command -v systemctl >/dev/null 2>&1; then systemctl disable wg-quick@warp.service >/dev/null 2>&1 || true; fi\necho "5/6 配置文件与开机自启已清除"\n\n# 6. 验证\nsleep 1\nNATIVE_IP=$(curl -4 -s -m 8 https://api.ipify.org 2>/dev/null)\nWARP_LEFT=$(ip link show warp 2>/dev/null | wc -l)\necho "6/6 完成: 本机出口=${NATIVE_IP}, warp接口残留=${WARP_LEFT}"\necho "RESULT|UNINSTALLED|NATIVE_IP=${NATIVE_IP}|WARP_LEFT=${WARP_LEFT}" > "${WARP_RESULT_FILE:-/tmp/.warp_result}"\n'

@app.route('/api/warp_deploy', methods=['POST'])
def api_warp_deploy():
    """一键给送中节点装 WARP 分流（Google/YouTube/Gemini/AI 走 WARP，其余走原生；sing-box 出站，不影响 tailnet/SSH）。"""
    data = request.get_json() or {}
    server_ids = data.get("server_ids")
    cfg = load_config()
    servers = cfg.get("servers", [])
    if server_ids and len(server_ids) > 0:
        str_sids = [str(x) for x in server_ids]
        targets = [s for s in servers if str(s.get("id")) in str_sids]
    else:
        targets = servers
    if not targets:
        return jsonify({"success": False, "message": "未找到任何目标 VPS"}), 400

    task_id = create_task("warp_deploy", "", f"安装WARP+刷IP ({len(targets)} 台)")
    try:
        max_try = int(data.get("max_try") or 10)
    except (TypeError, ValueError):
        return jsonify({"success": False, "message": "max_try 必须是 1-30 的整数"}), 400
    max_try = max(1, min(max_try, 30))
    remote = WARP_REMOTE.replace("MAX_TRY=${WARP_MAX_TRY:-10}", "MAX_TRY=%d" % max_try, 1)
    job_tag = task_id.replace("-", "")[:10]

    from concurrent.futures import ThreadPoolExecutor

    def run_single(srv):
        import hashlib, time
        s_name = srv.get("name") or srv.get("host")
        s_host = srv.get("host")
        s_port = srv.get("port", 22)
        user = srv.get("user", "root")
        pwd = srv.get("password")
        key = srv.get("private_key")
        tag = job_tag + "_" + hashlib.md5(str(srv.get("id") or s_host).encode()).hexdigest()[:8]
        result_file = "/tmp/.warp_result_" + tag
        log_file = "/tmp/.warp_log_" + tag
        script_file = "/tmp/.warp_run_" + tag + ".sh"
        remote_this = remote.replace("${WARP_RESULT_FILE:-/tmp/.warp_result}", result_file) \
                            .replace("${WARP_LOG_FILE:-/tmp/.warp_log}", log_file)
        append_task_log(task_id, f"▶ 开始给 {s_name} ({s_host}) 安装 WARP ...", step=f"安装 {s_name}")

        # 后台启动命令：base64 传脚本（避免 heredoc/PTY 转义）→ nohup 脱离 SSH → 立即返回
        import base64 as _b64
        script_b64 = _b64.b64encode(remote_this.encode()).decode()
        launcher = (
            "echo " + script_b64 + " | base64 -d > " + script_file + "\n"
            "chmod +x " + script_file + "\n"
            "rm -f " + result_file + " " + log_file + "\n"
            "setsid nohup bash " + script_file + " >/dev/null 2>&1 < /dev/null &\n"
            "sleep 2\n"
            "echo LAUNCHED"
        )
        try:
            runner = SSHRunner(s_host, s_port, user, pwd, key, timeout=15)
            runner.connect()
            code, out = runner.run_cmd(launcher, timeout=20, pty=False)
            runner.close()
            if "LAUNCHED" not in out:
                append_task_log(task_id, f"  ✗ {s_name}: 后台启动失败 | {strip_ansi(out)[-200:]}", step=f"完成 {s_name}")
                return {"name": s_name, "success": False, "error": "后台启动失败"}
        except Exception as ex:
            try: runner.close()
            except Exception: pass
            append_task_log(task_id, f"  ✗ {s_name}: 下发失败 - {ex}", step=f"完成 {s_name}")
            return {"name": s_name, "success": False, "error": str(ex)}

        # 轮询结果文件（每次独立短 SSH 连接，脚本在目标机后台跑，SSH断了不影响）
        deadline = time.time() + 600
        seen_lines = 0
        last_result = ""
        while time.time() < deadline:
            time.sleep(5)
            try:
                r2 = SSHRunner(s_host, s_port, user, pwd, key, timeout=10)
                r2.connect()
                # 读新日志行 + 结果文件
                cmd = (f"tail -n +{seen_lines+1} {log_file} 2>/dev/null; "
                       f"echo '---LINES---'; wc -l < {log_file} 2>/dev/null; "
                       f"echo '---RESULT---'; cat {result_file} 2>/dev/null")
                c2, o2 = r2.run_cmd(cmd, timeout=12)
                r2.close()
                clean2 = strip_ansi(o2)
                if "---LINES---" in clean2:
                    logpart, rest = clean2.split("---LINES---", 1)
                    for ln in logpart.splitlines():
                        if ln.strip():
                            append_task_log(task_id, f"  {ln.strip()}", step=f"安装 {s_name}")
                    m = re.search(r'---LINES---\s*(\d+)', clean2)
                    if m:
                        seen_lines = int(m.group(1))
                if "---RESULT---" in clean2:
                    res = clean2.split("---RESULT---", 1)[1].strip()
                    if res.startswith("RESULT|") or res.startswith("FAIL|"):
                        last_result = res
                        break
            except Exception:
                continue
        if not last_result:
            append_task_log(task_id, f"  ✗ {s_name}: 超时未获得结果（600s）", step=f"完成 {s_name}")
            return {"name": s_name, "success": False, "error": "轮询超时"}
        if last_result.startswith("FAIL|"):
            append_task_log(task_id, f"  ✗ {s_name}: {last_result}", step=f"完成 {s_name}")
            return {"name": s_name, "success": False, "error": last_result}
        append_task_log(task_id, f"  ✓ {s_name}: {last_result}", step=f"完成 {s_name}")
        return {"name": s_name, "success": True, "result": last_result}

    def worker():
        append_task_log(task_id, f"开始批量安装 WARP 分流（Google/YouTube/Gemini/AI 走 WARP，其余走原生），共 {len(targets)} 台", step="初始化", progress=5)
        try:
            with ThreadPoolExecutor(max_workers=6) as ex:
                results = list(ex.map(run_single, targets))
            ok = sum(1 for r in results if r.get("success"))
            failed = len(targets) - ok
            append_task_log(task_id, f"=== 完成：{ok}/{len(targets)} 台安装成功，{failed} 台失败 ===", step="完成", progress=100)
            finish_task(task_id, success=(failed == 0), error=(None if failed == 0 else f"{failed}/{len(targets)} 台失败"))
        except Exception as ex:
            append_task_log(task_id, f"任务异常：{ex}", step="异常")
            finish_task(task_id, success=False, error=str(ex))

    threading.Thread(target=worker, daemon=True).start()
    return jsonify({"success": True, "task_id": task_id, "count": len(targets)})


@app.route('/api/warp_uninstall', methods=['POST'])
def api_warp_uninstall():
    """一键卸载 WARP 分流：关接口/清路由/移除 sing-box 分流/删配置/关自启。"""
    data = request.get_json() or {}
    server_ids = data.get("server_ids")
    cfg = load_config()
    servers = cfg.get("servers", [])
    if server_ids and len(server_ids) > 0:
        str_sids = [str(x) for x in server_ids]
        targets = [s for s in servers if str(s.get("id")) in str_sids]
    else:
        targets = servers
    if not targets:
        return jsonify({"success": False, "message": "未找到任何目标 VPS"}), 400

    task_id = create_task("warp_uninstall", "", f"卸载WARP ({len(targets)} 台)")
    job_tag = task_id.replace("-", "")[:10]

    from concurrent.futures import ThreadPoolExecutor

    def run_single(srv):
        import hashlib, time, base64 as _b64
        s_name = srv.get("name") or srv.get("host")
        s_host = srv.get("host"); s_port = srv.get("port", 22)
        user = srv.get("user", "root"); pwd = srv.get("password"); key = srv.get("private_key")
        tag = job_tag + "_" + hashlib.md5(str(srv.get("id") or s_host).encode()).hexdigest()[:8]
        result_file = "/tmp/.warp_result_" + tag
        log_file = "/tmp/.warp_log_" + tag
        script_file = "/tmp/.warp_run_" + tag + ".sh"
        remote_this = WARP_UNINSTALL.replace("${WARP_RESULT_FILE:-/tmp/.warp_result}", result_file) \
                                    .replace("${WARP_LOG_FILE:-/tmp/.warp_log}", log_file)
        append_task_log(task_id, f"▶ 开始给 {s_name} ({s_host}) 卸载 WARP ...", step=f"卸载 {s_name}")
        try:
            runner = SSHRunner(s_host, s_port, user, pwd, key, timeout=15)
            runner.connect()
            script_b64 = _b64.b64encode(remote_this.encode()).decode()
            launcher = (
                "echo " + script_b64 + " | base64 -d > " + script_file + "\n"
                "chmod +x " + script_file + "\n"
                "rm -f " + result_file + " " + log_file + "\n"
                "setsid nohup bash " + script_file + " >/dev/null 2>&1 < /dev/null &\n"
                "sleep 2\n"
                "echo LAUNCHED"
            )
            code, out = runner.run_cmd(launcher, timeout=20, pty=False)
            runner.close()
            if "LAUNCHED" not in out:
                append_task_log(task_id, f"  ✗ {s_name}: 后台启动失败 | {strip_ansi(out)[-200:]}", step=f"完成 {s_name}")
                return {"name": s_name, "success": False, "error": "后台启动失败"}
        except Exception as ex:
            try: runner.close()
            except Exception: pass
            append_task_log(task_id, f"  ✗ {s_name}: 下发失败 - {ex}", step=f"完成 {s_name}")
            return {"name": s_name, "success": False, "error": str(ex)}

        deadline = time.time() + 300
        seen_lines = 0
        last_result = ""
        while time.time() < deadline:
            time.sleep(3)
            try:
                r2 = SSHRunner(s_host, s_port, user, pwd, key, timeout=10)
                r2.connect()
                cmd = (f"tail -n +{seen_lines+1} {log_file} 2>/dev/null; "
                       f"echo '---LINES---'; wc -l < {log_file} 2>/dev/null; "
                       f"echo '---RESULT---'; cat {result_file} 2>/dev/null")
                c2, o2 = r2.run_cmd(cmd, timeout=12)
                r2.close()
                clean2 = strip_ansi(o2)
                if "---LINES---" in clean2:
                    logpart, rest = clean2.split("---LINES---", 1)
                    for ln in logpart.splitlines():
                        if ln.strip():
                            append_task_log(task_id, f"  {ln.strip()}", step=f"卸载 {s_name}")
                    m = re.search(r'---LINES---\s*(\d+)', clean2)
                    if m: seen_lines = int(m.group(1))
                if "---RESULT---" in clean2:
                    res = clean2.split("---RESULT---", 1)[1].strip()
                    if res.startswith("RESULT|") or res.startswith("FAIL|"):
                        last_result = res; break
            except Exception:
                continue
        if not last_result:
            append_task_log(task_id, f"  ✗ {s_name}: 超时未获得结果（300s）", step=f"完成 {s_name}")
            return {"name": s_name, "success": False, "error": "轮询超时"}
        if last_result.startswith("FAIL|"):
            append_task_log(task_id, f"  ✗ {s_name}: {last_result}", step=f"完成 {s_name}")
            return {"name": s_name, "success": False, "error": last_result}

        # 清掉卡片上的 warp 检测结果（保留 native）——异步，避免阻塞任务完成
        srv_id = srv.get("id")
        def _clear_card():
            try:
                with config_lock:
                    cur = load_config()
                    updated_sz = None
                    for x in cur.get("servers", []):
                        if str(x.get("id")) == str(srv_id):
                            z = x.get("sz_status")
                            if z and isinstance(z, dict):
                                z.pop("warp", None)
                                z["checked_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                                if z.get("probe_mode") == "split":
                                    z["probe_mode"] = "native"
                                    if z.get("native"):
                                        nz = z["native"]
                                        for k in ("verdict","level","hits","exit_ip"):
                                            if k in nz: z[k] = nz[k]
                                updated_sz = dict(z)
                            break
                    save_config_unlocked(cur)
                if updated_sz is not None:
                    _auto_update(str(srv_id), "sz_status", updated_sz)
            except Exception:
                pass
        threading.Thread(target=_clear_card, daemon=True).start()
        append_task_log(task_id, f"  ✓ {s_name}: {last_result}", step=f"完成 {s_name}")
        return {"name": s_name, "success": True, "result": last_result}

    def worker():
        append_task_log(task_id, f"开始批量卸载 WARP，共 {len(targets)} 台", step="初始化", progress=5)
        try:
            with ThreadPoolExecutor(max_workers=6) as ex:
                results = list(ex.map(run_single, targets))
            ok = sum(1 for r in results if r.get("success"))
            failed = len(targets) - ok
            append_task_log(task_id, f"=== 完成：{ok}/{len(targets)} 台卸载成功，{failed} 台失败 ===", step="完成", progress=100)
            finish_task(task_id, success=(failed == 0), error=(None if failed == 0 else f"{failed}/{len(targets)} 台失败"))
        except Exception as ex:
            append_task_log(task_id, f"任务异常：{ex}", step="异常")
            finish_task(task_id, success=False, error=str(ex))

    threading.Thread(target=worker, daemon=True).start()
    return jsonify({"success": True, "task_id": task_id, "count": len(targets)})


@app.route('/api/sendzhong_check', methods=['POST'])
def api_sendzhong_check():
    """送中检测：立即创建任务返回，后台 SSH 实测各 VPS 出口，日志写入任务控制台。"""
    data = request.get_json() or {}
    server_ids = data.get("server_ids")
    cfg = load_config()
    servers = cfg.get("servers", [])
    if server_ids and len(server_ids) > 0:
        str_sids = [str(x) for x in server_ids]
        targets = [s for s in servers if str(s.get("id")) in str_sids]
    else:
        targets = servers
    if not targets:
        return jsonify({"success": False, "message": "未找到任何目标 VPS"}), 400

    task_id = create_task("sendzhong", "", f"送中检测 ({len(targets)} 台)")

    # 送中判定统一走 IPv4：Google 的地区判定以 IPv4 出口为准，且节点出站多为 IPv4；
    # 用 redirect_url 不跟随跳转（跟随会丢失 hkredirect 特征），四判据交叉验证避免漏判/错判。
    probe = 'echo IyEvdXNyL2Jpbi9lbnYgYmFzaAojIOmAgeS4reWPjOWHuuWPo+aOoua1i++8muacrOacuuWOn+eUnyArIFdBUlDvvIjlhoXmoLjnvZHljaEgLyBzaW5nLWJveCB3aXJlZ3VhcmQg5Ye656uZIC8g5Y6f55Sf5bey6LWwIFdBUlDvvIkKIyDovpPlh7o6CiMgICBOQVRJVkV8aXB8Z3xnbXxuYnx5CiMgICBXQVJQU1RBVEV8a2luZHxkZXRhaWwgICAgICAgICAga2luZDogbmF0aXZlX3dhcnAgfCBrZXJuZWxfb2sgfCBrZXJuZWxfb2ZmIHwgc2luZ2JveCB8IGFic2VudCB8IC4uLgojICAgV0FSUHxpcHxnfGdtfG5ifHkgICAgICAgICAgICAgIO+8iOiDveaOoua1i+WIsCBXQVJQIOWHuuWPo+aXtui+k+WHuu+8iQojICAgV0FSUElQfGlwCiMgICBOQVRJVkVXQVJQfG9ufG9mZgpleHBvcnQgUEFUSD0vdXNyL2xvY2FsL3NiaW46L3Vzci9sb2NhbC9iaW46L3Vzci9zYmluOi91c3IvYmluOi9zYmluOi9iaW4KClAoKXsKICBUPSIkMSI7IHNoaWZ0CiAgSVA9JCgiJEAiIC1tIDEwIGh0dHBzOi8vYXBpLmlwaWZ5Lm9yZyAyPi9kZXYvbnVsbCkKICBHPSQoIiRAIiAtbSAxMiAtbyAvZGV2L251bGwgLXcgJyV7cmVkaXJlY3RfdXJsfScgaHR0cHM6Ly93d3cuZ29vZ2xlLmNvbS8gMj4vZGV2L251bGwpCiAgR009JCgiJEAiIC1tIDEyIC1BICdNb3ppbGxhLzUuMCAoaVBob25lOyBDUFUgaVBob25lIE9TIDE4XzAgbGlrZSBNYWMgT1MgWCkgQXBwbGVXZWJLaXQvNjA1LjEuMTUnIC1vIC9kZXYvbnVsbCAtdyAnJXtyZWRpcmVjdF91cmx9JyBodHRwczovL3d3dy5nb29nbGUuY29tLyAyPi9kZXYvbnVsbCkKICBOQj0kKCIkQCIgLUwgLW0gMTUgLW8gL2Rldi9udWxsIC13ICcle3VybF9lZmZlY3RpdmV9JyBodHRwczovL25vdGVib29rbG0uZ29vZ2xlLmNvbS8gMj4vZGV2L251bGwpCiAgWT0kKCIkQCIgLUwgLW0gMTUgJ2h0dHBzOi8vd3d3LnlvdXR1YmUuY29tL3JlZD9obD1lbicgMj4vZGV2L251bGwgfCBncmVwIC1pbyAnbm90IGF2YWlsYWJsZSBpbiB5b3VyIGNvdW50cnknIHwgaGVhZCAtMSkKICBlY2hvICIke1R9fCR7SVB9fCR7R318JHtHTX18JHtOQn18JHtZfSIKfQoKIyDnlKggY2xvdWRmbGFyZSB0cmFjZSDliKTmlq3mn5DmnaHlh7rlj6PmmK/lkKbnnJ/nmoTnu4/ov4cgV0FSUO+8iOadg+WogeWIpOaNru+8jOavlOWvueavlCBJUCDlj6/pnaDvvIkKdHJhY2Vfd2FycCgpewogICIkQCIgLW0gMTAgaHR0cHM6Ly93d3cuY2xvdWRmbGFyZS5jb20vY2RuLWNnaS90cmFjZSAyPi9kZXYvbnVsbCB8IHNlZCAtbiAncy9ed2FycD0vL3AnIHwgaGVhZCAtMQp9CgpQIE5BVElWRSBjdXJsIC00IC1zCgpOQVRfV0FSUD0kKHRyYWNlX3dhcnAgY3VybCAtNCAtcykKZWNobyAiTkFUSVZFV0FSUHwke05BVF9XQVJQOi11bmtub3dufXwtIgoKIyAtLS0gMS4g5Y6f55Sf5Ye65Y+j5pys6Lqr5bey5ZyoIFdBUlAg5LiK77yI5bi46KeB5LqO5pW05py6IHdnY2Yg5YWo5bGA6Lev55Sx77yJLS0tCmlmIFsgIiROQVRfV0FSUCIgPSAib24iIF07IHRoZW4KICBlY2hvICJXQVJQU1RBVEV8bmF0aXZlX3dhcnB8bmF0aXZlLWVncmVzcy1pcy13YXJwIgogIGVjaG8gIldBUlBJUHwkKGN1cmwgLTQgLXMgLW0gOCBodHRwczovL2FwaS5pcGlmeS5vcmcgMj4vZGV2L251bGwpIgogIGV4aXQgMApmaQoKIyAtLS0gMi4g5YaF5qC4572R5Y2h77yId2ctcXVpY2sgLyB3Z2Nm77yJLS0tCldJRj0iIgpmb3IgYyBpbiB3YXJwIHdnY2Ygd2djZi13YXJwIHdhcnAtb3V0OyBkbwogIFsgLWUgIi9zeXMvY2xhc3MvbmV0LyRjIiBdICYmIHsgV0lGPSIkYyI7IGJyZWFrOyB9CmRvbmUKaWYgWyAteiAiJFdJRiIgXSAmJiBjb21tYW5kIC12IGlwID4vZGV2L251bGwgMj4mMTsgdGhlbgogIFdJRj0kKGlwIC1vIGxpbmsgMj4vZGV2L251bGwgfCBhd2sgLUYnOiAnICd7cHJpbnQgJDJ9JyB8IGdyZXAgLUUgJ14od2FycHx3Z2NmKScgfCBoZWFkIC0xKQpmaQoKaWYgWyAtbiAiJFdJRiIgXTsgdGhlbgogIFdfV0FSUD0kKHRyYWNlX3dhcnAgY3VybCAtNCAtcyAtLWludGVyZmFjZSAiJFdJRiIpCiAgaWYgWyAiJFdfV0FSUCIgPSAib24iIF07IHRoZW4KICAgIGVjaG8gIldBUlBTVEFURXxrZXJuZWxfb2t8JFdJRiIKICAgIFAgV0FSUCBjdXJsIC00IC1zIC0taW50ZXJmYWNlICIkV0lGIgogIGVsc2UKICAgICMg572R5Y2h5Zyo5L2G5Ye65Y+j5rKh6LWwIFdBUlDvvIjot6/nlLEv6KGo5pyq55Sf5pWI77yJCiAgICBlY2hvICJXQVJQU1RBVEV8a2VybmVsX29mZnwkV0lGLHdhcnA9JHtXX1dBUlA6LXVua25vd259IgogIGZpCiAgZXhpdCAwCmZpCgojIC0tLSAzLiBzaW5nLWJveCDlhoXnva4gd2lyZWd1YXJkIOWHuuermSAtLS0KU0JfQ0ZHPS9ldGMvc2luZy1ib3gvY29uZmlnLmpzb24KU0JfVEFHPSIiCmlmIFsgLWYgIiRTQl9DRkciIF0gJiYgY29tbWFuZCAtdiBweXRob24zID4vZGV2L251bGwgMj4mMTsgdGhlbgogIFNCX1RBRz0kKHB5dGhvbjMgLSAiJFNCX0NGRyIgPDwnUFknIDI+L2Rldi9udWxsCmltcG9ydCBqc29uLHN5cwp0cnk6CiAgICBjPWpzb24ubG9hZChvcGVuKHN5cy5hcmd2WzFdLGVuY29kaW5nPSJ1dGYtOCIpKQpleGNlcHQgRXhjZXB0aW9uOgogICAgc3lzLmV4aXQoMCkKZm9yIG8gaW4gYy5nZXQoIm91dGJvdW5kcyIsW10pOgogICAgdD1zdHIoby5nZXQoInRhZyIsIiIpKQogICAgaWYgdCBpbiAoIndhcnAtb3V0Iiwid2FycCIsIndhcnAtb3V0Ym91bmQiKSBhbmQgby5nZXQoInR5cGUiKSBpbiAoIndpcmVndWFyZCIsImRpcmVjdCIpOgogICAgICAgIHByaW50KHQpOyBicmVhawpQWQopCmZpCgppZiBbIC1uICIkU0JfVEFHIiBdICYmIGNvbW1hbmQgLXYgc2luZy1ib3ggPi9kZXYvbnVsbCAyPiYxOyB0aGVuCiAgV0lQPSQoc2luZy1ib3ggdG9vbHMgZmV0Y2ggLS1jb25maWcgIiRTQl9DRkciIC0tb3V0Ym91bmQgIiRTQl9UQUciIGh0dHBzOi8vYXBpLmlwaWZ5Lm9yZyAyPi9kZXYvbnVsbCB8IHRyIC1kICdcclxuJykKICBpZiBbIC1uICIkV0lQIiBdOyB0aGVuCiAgICBlY2hvICJXQVJQU1RBVEV8c2luZ2JveHwkU0JfVEFHIgogICAgZWNobyAiV0FSUElQfCRXSVAiCiAgICBHPSQoc2luZy1ib3ggdG9vbHMgZmV0Y2ggLS1jb25maWcgIiRTQl9DRkciIC0tb3V0Ym91bmQgIiRTQl9UQUciIGh0dHBzOi8vd3d3Lmdvb2dsZS5jb20vIDI+L2Rldi9udWxsIHwgZ3JlcCAtaW8gJ2dvb2dsZVwuY29tXC5oa1x8Z29vZ2xlXC5jblx8Y29uc2VudFwuZ29vZ2xlXC5jb21cfHNvcnJ5JyB8IGhlYWQgLTEpCiAgICBlY2hvICJXQVJQfCRXSVB8JEd8fHwiCiAgZWxzZQogICAgZWNobyAiV0FSUFNUQVRFfHNpbmdib3hfcHJvYmVfZmFpbGVkfCRTQl9UQUciCiAgZmkKZWxpZiBbIC1uICIkU0JfVEFHIiBdOyB0aGVuCiAgZWNobyAiV0FSUFNUQVRFfHNpbmdib3hfbm9fYmluYXJ5fCRTQl9UQUciCmVsc2UKICBlY2hvICJXQVJQU1RBVEV8YWJzZW50fC0iCmZpCg== | base64 -d | bash'

    import re as _re
    from concurrent.futures import ThreadPoolExecutor

    def run_single(srv):
        s_name = srv.get("name") or srv.get("host")
        s_host = srv.get("host")
        s_port = srv.get("port", 22)
        user = srv.get("user", "root")
        pwd = srv.get("password")
        key = srv.get("private_key")
        runner = SSHRunner(s_host, s_port, user, pwd, key, timeout=12)
        append_task_log(task_id, f"▶ 开始检测 {s_name} ({s_host}) ...", step=f"检测 {s_name}")
        try:
            runner.connect()
            code, out = runner.run_cmd(probe, timeout=150)
            runner.close()
            native_line = ""; warp_line = ""
            warp_state = "absent"; warp_ip = ""
            for ln in out.splitlines():
                ln = ln.strip()
                if ln.startswith("NATIVE|"): native_line = ln
                elif ln.startswith("WARP|"): warp_line = ln
                elif ln.startswith("WARPSTATE|"):
                    _p = ln.split("|", 2); warp_state = _p[1] if len(_p) > 1 else "absent"
                elif ln.startswith("WARPIP|"):
                    warp_ip = ln.split("|", 1)[1].strip()
            if not native_line:
                append_task_log(task_id, f"  ✗ {s_name}: 检测命令无有效返回", step=f"完成 {s_name}")
                return {"name": s_name, "success": False, "error": "无有效返回"}
            native_f = native_line.split("|")[1:6]
            warp_f = warp_line.split("|")[1:6] if warp_line else None

            def judge(fields):
                ip_, g_, gm_, nb_, y_ = (fields + [""] * 5)[:5]
                gs = bool(g_ and ("google.com.hk" in g_ or "google.cn" in g_ or "google.com.tw" in g_) and "hkredirect" in g_)
                gms = bool(gm_ and ("google.cn" in gm_ or "google.com.hk" in gm_))
                nbs = bool(nb_ and "location=unsupported" in nb_)
                ys = bool(y_ and "not available in your country" in y_.lower())
                detail = [("Google跳转", gs, g_ or "-"), ("iPhone跳转", gms, gm_ or "-"),
                          ("NotebookLM", nbs, nb_ or "-"), ("YouTube", ys, "受限" if ys else "正常")]
                hits_ = sum(1 for _, h, _ in detail if h)
                if hits_ >= 2: verdict_, level_ = "确认送中", "danger"
                elif hits_ == 1: verdict_, level_ = "疑似送中", "warn"
                else: verdict_, level_ = "未送中", "safe"
                return {"verdict": verdict_, "level": level_, "hits": hits_, "total": 4,
                        "exit_ip": ip_, "google_url": g_, "google_sent": gs, "iphone_sent": gms,
                        "notebooklm_sent": nbs, "youtube_sent": ys,
                        "detail": [{"name": n, "sent": h, "value": v[:120]} for n, h, v in detail]}

            def fmt(label, r):
                icon_ = {"danger": "🚫", "warn": "⚠️", "safe": "✅"}[r["level"]]
                marks_ = " ".join(f"{d['name']}={'X' if d['sent'] else 'O'}" for d in r["detail"])
                append_task_log(task_id, f"  {icon_} {s_name} [{label}]: {r['verdict']} ({r['hits']}/4) | 出口IPv4={r['exit_ip']} | {marks_}", step=f"完成 {s_name}")
                for d in r["detail"]:
                    append_task_log(task_id, f"      {'✗' if d['sent'] else '✓'} {d['name']}: {d['value'][:120]}")

            native = judge(native_f)
            warp = judge(warp_f) if warp_f and any(warp_f) else None
            fmt("本机原生IP", native)
            if warp:
                fmt("WARP出口", warp)
            elif warp_state == "native_warp":
                append_task_log(task_id, f"  ℹ {s_name} [WARP]: 原生出口已在 WARP 上（出口IPv4={warp_ip or 'n/a'}），以本机原生结果为准", step=f"完成 {s_name}")
            elif warp_state in ("singbox", "kernel_ok") and warp_ip:
                append_task_log(task_id, f"  ℹ {s_name} [WARP出口]: 出口IPv4={warp_ip}（{warp_state}，仅 IP 可测，送中判据需客户端实测）", step=f"完成 {s_name}")
            elif warp_state == "kernel_off":
                append_task_log(task_id, f"  ⚠ {s_name}: 检测到 WARP 网卡但出口未走 WARP（warp!=on），WARP 实际未生效", step=f"完成 {s_name}")
            elif warp_state in ("singbox_probe_failed", "singbox_no_binary"):
                append_task_log(task_id, f"  ⚠ {s_name}: WARP 分流已配置但探测失败（{warp_state}），请检查 WARP 出站与内核", step=f"完成 {s_name}")
            # 卡片主状态：装了分流以 warp 为准（反映用户实际访问出口），否则用原生
            main_r = warp if warp else native
            verdict, level, hits, ip = main_r["verdict"], main_r["level"], main_r["hits"], main_r["exit_ip"]
            if warp:
                _pm = "split"
            elif warp_state == "native_warp":
                _pm = "native_warp"
            elif warp_state in ("singbox", "kernel_ok"):
                _pm = "warp_ip_only"
            else:
                _pm = "native"
            _wb = warp_state in ("singbox_probe_failed", "singbox_no_binary", "kernel_off")
            sz_status = {
                "verdict": verdict, "level": level, "hits": hits, "total": 4,
                "exit_ip": ip, "probe_mode": _pm,
                "warp_state": warp_state, "warp_ip": warp_ip, "warp_broken": _wb,
                "google_url": main_r["google_url"], "google_sent": main_r["google_sent"],
                "iphone_sent": main_r["iphone_sent"], "notebooklm_sent": main_r["notebooklm_sent"],
                "youtube_sent": main_r["youtube_sent"], "detail": main_r["detail"],
                "native": native, "warp": warp,
                "checked_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            }
            srv_id = srv.get("id")
            try:
                with config_lock:
                    cur = load_config()
                    for x in cur.get("servers", []):
                        if str(x.get("id")) == str(srv_id):
                            x["sz_status"] = sz_status
                            break
                    save_config_unlocked(cur)
                _auto_update(str(srv_id), "sz_status", sz_status)
            except Exception as ce:
                append_task_log(task_id, f"  (卡片状态写入失败: {ce})", step=f"完成 {s_name}")
            return {"name": s_name, "success": True, "verdict": verdict, "level": level,
                    "hits": hits, "exit_ip": ip,
                    "native": {"verdict": native["verdict"], "level": native["level"], "hits": native["hits"], "exit_ip": native["exit_ip"]},
                    "warp": ({"verdict": warp["verdict"], "level": warp["level"], "hits": warp["hits"], "exit_ip": warp["exit_ip"]} if warp else None)}
        except Exception as ex:
            try: runner.close()
            except Exception: pass
            append_task_log(task_id, f"  ✗ {s_name}: 失败 - {ex}", step=f"完成 {s_name}")
            return {"name": s_name, "success": False, "error": str(ex)}

    def worker():
        append_task_log(task_id, f"送中检测开始，共 {len(targets)} 台（双判据：Google跳转 + YouTube地区限制）", step="初始化", progress=5)
        try:
            with ThreadPoolExecutor(max_workers=8) as ex:
                results = list(ex.map(run_single, targets))
            ok = sum(1 for r in results if r.get("success"))
            sent = sum(1 for r in results if r.get("success") and r.get("hits", 0) >= 1)
            append_task_log(task_id,
                f"=== 检测完成：{ok}/{len(targets)} 台成功，其中 {sent} 台判定送中/疑似 ===",
                step="完成", progress=100)
            finish_task(task_id, success=True)
        except Exception as ex:
            append_task_log(task_id, f"任务异常：{ex}", step="异常")
            finish_task(task_id, success=False, error=str(ex))

    threading.Thread(target=worker, daemon=True).start()
    return jsonify({"success": True, "task_id": task_id, "count": len(targets)})


@app.route('/api/server/exec_cmd', methods=['POST'])
def exec_custom_cmd():
    """Execute arbitrary shell command on specified or all VPSs concurrently and return structured outputs."""
    data = request.get_json() or {}
    cmd = (data.get("cmd") or "").strip()
    server_ids = data.get("server_ids")
    try:
        timeout = int(data.get("timeout") or 30)
    except (TypeError, ValueError):
        timeout = 30
    timeout = max(1, min(timeout, 300))

    if not cmd:
        return jsonify({"success": False, "message": "执行命令不能为空"}), 400

    cfg = load_config()
    servers = cfg.get("servers", [])
    if server_ids and len(server_ids) > 0:
        str_sids = [str(x) for x in server_ids]
        targets = [s for s in servers if str(s.get("id")) in str_sids]
    else:
        targets = servers

    if not targets:
        return jsonify({"success": False, "message": "未找到任何目标 VPS"}), 400

    app.logger.warning("[audit] exec_cmd ip=%s targets=%d cmd=%r", get_client_ip(), len(targets), cmd[:200])

    from concurrent.futures import ThreadPoolExecutor

    def run_single(srv):
        s_id = srv.get("id")
        s_name = srv.get("name") or srv.get("host")
        s_host = srv.get("host")
        s_port = srv.get("port", 22)
        user = srv.get("user", "root")
        pwd = srv.get("password")
        key = srv.get("private_key")

        runner = SSHRunner(s_host, s_port, user, pwd, key, timeout=10)
        t_start = time.time()
        try:
            runner.connect()
            code, out = runner.run_cmd(cmd, timeout=timeout)
            duration = round((time.time() - t_start) * 1000)
            return {
                "id": s_id,
                "name": s_name,
                "host": s_host,
                "port": s_port,
                "success": (code == 0),
                "code": code,
                "output": strip_ansi(out),
                "duration_ms": duration,
                "error": ""
            }
        except Exception as ex:
            duration = round((time.time() - t_start) * 1000)
            return {
                "id": s_id,
                "name": s_name,
                "host": s_host,
                "port": s_port,
                "success": False,
                "code": -1,
                "output": "",
                "duration_ms": duration,
                "error": str(ex)
            }
        finally:
            runner.close()

    max_w = min(16, max(1, len(targets)))
    with ThreadPoolExecutor(max_workers=max_w) as executor:
        results = list(executor.map(run_single, targets))

    success_count = sum(1 for r in results if r["success"])
    fail_count = len(results) - success_count

    return jsonify({
        "success": True,
        "cmd": cmd,
        "total": len(targets),
        "success_count": success_count,
        "fail_count": fail_count,
        "results": results
    })



# ------------------------------------------------------------------------------
# Periodic Background Inspector Worker
# ------------------------------------------------------------------------------
def background_periodic_inspector():
    from concurrent.futures import ThreadPoolExecutor
    while True:
        try:
            cfg = load_config()
            g = cfg.get("global", {})
            if g.get("auto_inspect", False):
                interval_min = int(g.get("auto_inspect_interval", 60))
                servers = cfg.get("servers", [])
                if servers:
                    max_w = min(max(1, int(g.get("concurrency", 5))), len(servers), 10)
                    with ThreadPoolExecutor(max_workers=max_w) as ex:
                        pairs = list(ex.map(lambda s: (s.get("id"), inspect_server_sync(s)), servers))
                    with config_lock:
                        cur = load_config()
                        res_map = {str(sid): res for sid, res in pairs}
                        for target in cur.get("servers", []):
                            res = res_map.get(str(target.get("id")))
                            if res is None:
                                continue
                            target["last_check_result"] = res
                            if res.get("success"):
                                target["status"] = "online" if res.get("singbox_running") else "warning"
                                target["latency_ms"] = res.get("latency_ms")
                                if res.get("bbr"):
                                    target["bbr_info"] = res.get("bbr")
                            else:
                                target["status"] = "error"
                        save_config_unlocked(cur)
                    sync_health_to_sub_panel()
                time.sleep(max(interval_min * 60, 60))
            else:
                time.sleep(30)
        except Exception:
            time.sleep(30)

inspector_thread = threading.Thread(target=background_periodic_inspector, daemon=True)
inspector_thread.start()

# ==============================================================================
# Komari 探针集成 (一键添加 + 档案写入 + 实时回显)
# ==============================================================================
KOMARI_CONFIG_KEY = "komari"  # global 下的子字典

def get_komari_config(cfg=None):
    """取 Komari 配置"""
    if cfg is None:
        cfg = load_config()
    g = cfg.get("global", {})
    k = g.get(KOMARI_CONFIG_KEY, {})
    return {
        "url": (k.get("url") or "").strip().rstrip("/"),
        "api_key": k.get("api_key", ""),
    }

def komari_api(method, path, payload=None, timeout=25):
    """调用 Komari API，Bearer token 鉴权。返回 (ok, data)"""
    kc = get_komari_config()
    if not kc["url"]:
        return False, {"error": "未配置 Komari 探针地址"}
    parsed = urllib.parse.urlparse(kc["url"])
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return False, {"error": "Komari 探针地址格式非法"}
    if not kc["api_key"]:
        return False, {"error": "未配置 Komari API Key"}
    url = kc["url"] + path
    headers = {"Authorization": "Bearer " + kc["api_key"], "Content-Type": "application/json"}
    try:
        req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8") if payload is not None else None,
                                     headers=headers, method=method)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            try:
                return True, json.loads(body)
            except Exception:
                return True, {"raw": body}
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")
        return False, {"error": f"HTTP {e.code}: {body[:200]}"}
    except Exception as e:
        return False, {"error": str(e)}

def komari_rpc(method, params=None, timeout=25):
    """调用 Komari JSON-RPC2，返回 (ok, result)"""
    kc = get_komari_config()
    if not kc["url"] or urllib.parse.urlparse(kc["url"]).scheme not in ("http", "https"):
        return False, {"error": "未配置合法的 Komari 探针地址"}
    if not kc["api_key"]:
        return False, {"error": "未配置 Komari API Key"}
    payload = {"jsonrpc": "2.0", "method": method, "params": params or {}, "id": 1}
    req = urllib.request.Request(
        kc["url"] + "/api/rpc2",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Authorization": "Bearer " + kc["api_key"], "Content-Type": "application/json"},
        method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            d = json.loads(resp.read().decode("utf-8", errors="replace"))
            if "error" in d:
                return False, d["error"]
            return True, d.get("result")
    except Exception as e:
        return False, {"error": str(e)}

def build_komari_archive(server):
    """从 server 档案构造 Komari edit 字段"""
    arch = {}
    name = (server.get("komari_name") or server.get("name") or server.get("host") or "").strip()
    if name:
        arch["name"] = name
    price = server.get("price")
    if price not in (None, ""):
        try:
            arch["price"] = float(price)
        except (ValueError, TypeError):
            pass
    cur = (server.get("currency") or "").strip()
    if cur:
        arch["currency"] = cur
    cycle = server.get("billing_cycle")
    if cycle not in (None, ""):
        try:
            arch["billing_cycle"] = int(cycle)
        except (ValueError, TypeError):
            pass
    limit = server.get("traffic_limit")
    if limit not in (None, ""):
        try:
            arch["traffic_limit"] = int(limit)  # bytes
        except (ValueError, TypeError):
            pass
    tltype = (server.get("traffic_limit_type") or "").strip()
    if tltype:
        arch["traffic_limit_type"] = tltype
    exp = (server.get("expired_at") or "").strip()
    if exp:
        arch["expired_at"] = exp if exp.endswith("Z") else (exp + "T00:00:00Z")
    grp = (server.get("komari_group") or "").strip()
    if grp:
        arch["group"] = grp
    return arch

def komari_install_agent_worker(task_id, server_id, token):
    """后台线程：SSH 装 komari-agent"""
    cfg = load_config()
    server = next((s for s in cfg.get("servers", []) if str(s.get("id")) == str(server_id)), None)
    if not server:
        finish_task(task_id, success=False, error="未找到服务器")
        return
    kc = get_komari_config(cfg)
    host = server.get("host"); port = server.get("port", 22)
    user = server.get("user", "root"); pwd = server.get("password"); key = server.get("private_key")
    runner = SSHRunner(host, port, user, pwd, key, timeout=15)
    try:
        append_task_log(task_id, f"SSH 连接 {host}:{port}...", step="连接", progress=10)
        runner.connect()
        install_cmd = (
            f"curl -fsSL -m 60 https://raw.githubusercontent.com/komari-monitor/komari-agent/main/install.sh "
            f"| bash -s -- --endpoint {shlex.quote(kc['url'] + '/')} --token {shlex.quote(str(token))}"
        )
        append_task_log(task_id, "正在下载并安装 komari-agent...", step="安装 Agent", progress=35)
        code, out = runner.run_cmd(install_cmd, log_callback=lambda ln: append_task_log(task_id, ln), timeout=180)
        if code != 0:
            finish_task(task_id, success=False, error=f"Agent 安装失败 (exit {code}): {out[-300:]}")
            return
        append_task_log(task_id, "Agent 安装完成，检查服务状态...", step="验证", progress=75)
        code2, out2 = runner.run_cmd("systemctl is-active komari-agent && /opt/komari/agent --version 2>/dev/null || true", timeout=30)
        append_task_log(task_id, out2.strip()[:300], step="验证", progress=90)
        finish_task(task_id, success=True)
    except Exception as e:
        finish_task(task_id, success=False, error=f"SSH 异常: {e}")

@app.route('/api/komari/config', methods=['GET', 'POST'])
def api_komari_config():
    """读取/保存 Komari 连接配置"""
    cfg = load_config()
    if request.method == 'GET':
        kc = get_komari_config(cfg)
        return jsonify({"success": True, "data": {"url": kc["url"], "api_key_set": bool(kc["api_key"])}})
    data = request.get_json(silent=True) or {}
    with config_lock:
        cfg = load_config()
        g = cfg.setdefault("global", {})
        k = g.setdefault(KOMARI_CONFIG_KEY, {})
        if "url" in data:
            k["url"] = data["url"].strip().rstrip("/")
        if "api_key" in data and data["api_key"].strip():
            k["api_key"] = data["api_key"].strip()
        save_config_unlocked(cfg)
    return jsonify({"success": True, "message": "Komari 配置已保存"})

@app.route('/api/komari/status', methods=['GET'])
def api_komari_status():
    """拉取 Komari 全部节点实时状态（RPC2 批量）并按 name/uuid 匹配 server"""
    ok, nodes_resp = komari_api("GET", "/api/admin/client/list")
    if not ok:
        return jsonify({"success": False, "message": nodes_resp.get("error", "拉取失败")})
    nodes = nodes_resp if isinstance(nodes_resp, list) else []

    # RPC2 批量拉实时状态
    latest = {}
    ok2, st = komari_rpc("common:getNodesLatestStatus")
    if ok2 and isinstance(st, dict):
        for uid, s in st.items():
            latest[str(uid).lower()] = s

    cfg = load_config()
    by_uuid = {}; by_name = {}
    for s in cfg.get("servers", []):
        if s.get("komari_uuid"):
            by_uuid[str(s["komari_uuid"]).lower()] = s
        by_name[(s.get("komari_name") or s.get("name") or "").strip()] = s

    result = []
    for n in nodes:
        uuid = n.get("uuid", "")
        matched = by_uuid.get(uuid.lower()) or by_name.get((n.get("name") or "").strip())
        rt = latest.get(uuid.lower(), {})
        traffic_used = (int(rt.get("net_total_up") or 0) + int(rt.get("net_total_down") or 0)) or None
        result.append({
            "uuid": uuid,
            "name": n.get("name"),
            "server_id": matched.get("id") if matched else None,
            "online": bool(rt.get("online", False)) if rt else None,
            "cpu_name": n.get("cpu_name"),
            "cpu_cores": n.get("cpu_cores"),
            "cpu_physical_cores": n.get("cpu_physical_cores"),
            "cpu_usage": rt.get("cpu"),
            "mem_total": rt.get("ram_total") or n.get("mem_total"),
            "mem_used": rt.get("ram"),
            "disk_total": rt.get("disk_total") or n.get("disk_total"),
            "disk_used": rt.get("disk"),
            "network_up": rt.get("net_out"),
            "network_down": rt.get("net_in"),
            "net_in": rt.get("net_in"),
            "net_out": rt.get("net_out"),
            "uptime": rt.get("uptime"),
            "connections": rt.get("connections"),
            "connections_udp": rt.get("connections_udp"),
            "process": rt.get("process"),
            "load": rt.get("load"),
            "ping": rt.get("ping"),
            "traffic_used": traffic_used,
            "traffic_limit": n.get("traffic_limit"),
            "ipv4": n.get("ipv4"),
            "region": n.get("region"),
            "os": n.get("os"),
            "version": n.get("version"),
            "price": n.get("price"),
            "currency": n.get("currency"),
            "billing_cycle": n.get("billing_cycle"),
            "expired_at": n.get("expired_at"),
            "group": n.get("group"),
            "updated_at": rt.get("time") or n.get("updated_at"),
        })
    return jsonify({"success": True, "data": result, "count": len(result)})

@app.route('/api/komari/add/<server_id>', methods=['POST'])
def api_komari_add(server_id):
    """一键添加：建节点 → 写档案 → 后台 SSH 装 agent"""
    cfg = load_config()
    server = next((s for s in cfg.get("servers", []) if str(s.get("id")) == str(server_id)), None)
    if not server:
        return jsonify({"success": False, "message": "服务器不存在"}), 404
    if server.get("komari_uuid"):
        return jsonify({"success": False, "message": "该服务器已加入探针，请勿重复添加"})

    data = request.get_json(silent=True) or {}
    name = (data.get("name") or server.get("komari_name") or server.get("name") or server.get("host")).strip()

    # 0. 查重：Komari 上若已有同名节点则直接关联，不重复创建
    ok_list, existing = komari_api("GET", "/api/admin/client/list")
    if ok_list and isinstance(existing, list):
        dup = next((x for x in existing if (x.get("name") or "").strip() == name), None)
        if dup:
            uuid = dup.get("uuid")
            with config_lock:
                cfg = load_config()
                s2 = next((s for s in cfg.get("servers", []) if str(s.get("id")) == str(server_id)), None)
                if s2:
                    s2["komari_uuid"] = uuid
                    s2["komari_token"] = dup.get("token", "")
                    s2["komari_name"] = name
                    s2["komari_added_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                for fld in ("price", "currency", "billing_cycle", "traffic_limit", "traffic_limit_type", "expired_at", "komari_group"):
                    if fld in data and s2:
                        s2[fld] = data[fld]
                save_config_unlocked(cfg)
            merged = dict(server)
            for fld in ("price", "currency", "billing_cycle", "traffic_limit", "traffic_limit_type", "expired_at", "komari_group"):
                if fld in data:
                    merged[fld] = data[fld]
            ok3, _ = komari_api("POST", f"/api/admin/client/{uuid}/edit", build_komari_archive(merged))
            return jsonify({"success": True, "uuid": uuid, "task_id": None, "linked_existing": True,
                            "message": f"Komari 已存在同名节点「{name}」，已直接关联并同步档案（未重复创建）"})

    # 1. 创建节点
    ok, resp = komari_api("POST", "/api/admin/client/add", {"name": name})
    if not ok:
        return jsonify({"success": False, "message": "创建节点失败: " + resp.get("error", "")})
    uuid = resp.get("uuid"); token = resp.get("token")
    if not uuid or not token:
        return jsonify({"success": False, "message": "创建节点返回异常: " + str(resp)[:200]})

    # 2. 写档案
    with config_lock:
        cfg = load_config()
        s2 = next((s for s in cfg.get("servers", []) if str(s.get("id")) == str(server_id)), None)
        if s2:
            s2["komari_uuid"] = uuid
            s2["komari_token"] = token
            s2["komari_name"] = name
            s2["komari_added_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        # 档案字段从请求体合并
        for fld in ("price", "currency", "billing_cycle", "traffic_limit", "traffic_limit_type", "expired_at", "komari_group"):
            if fld in data and s2:
                s2[fld] = data[fld]
        save_config_unlocked(cfg)
        archive_src = dict(s2) if s2 else dict(server)
    ok2, resp2 = komari_api("POST", f"/api/admin/client/{uuid}/edit", build_komari_archive(archive_src))
    if not ok2:
        app.logger.warning(f"Komari 档案写入失败: {resp2}")

    # 3. 后台装 agent
    task_id = create_task("komari_agent", server_id, name)
    t = threading.Thread(target=komari_install_agent_worker, args=(task_id, server_id, token), daemon=True)
    t.start()
    return jsonify({"success": True, "uuid": uuid, "task_id": task_id,
                    "message": f"节点已创建，正在后台安装 Agent（任务 {task_id}）"})

@app.route('/api/komari/link/<server_id>', methods=['POST'])
def api_komari_link(server_id):
    """手动匹配：把面板 server 关联到指定的 Komari 节点(uuid)"""
    cfg = load_config()
    server = next((s for s in cfg.get("servers", []) if str(s.get("id")) == str(server_id)), None)
    if not server:
        return jsonify({"success": False, "message": "服务器不存在"}), 404
    data = request.get_json(silent=True) or {}
    uuid = (data.get("uuid") or "").strip()
    if not uuid:
        return jsonify({"success": False, "message": "缺少节点 uuid"})

    # 校验该节点在 Komari 存在
    ok, info = komari_api("GET", f"/api/admin/client/{uuid}")
    if not ok or not isinstance(info, dict) or not info.get("uuid"):
        return jsonify({"success": False, "message": "Komari 上找不到该节点"})
    node = info

    # 检查是否已被别的 server 关联
    for s in cfg.get("servers", []):
        if str(s.get("id")) != str(server_id) and str(s.get("komari_uuid", "")) == str(uuid):
            return jsonify({"success": False, "message": f"该探针节点已被「{s.get('name')}」关联"})

    with config_lock:
        cfg = load_config()
        s2 = next((s for s in cfg.get("servers", []) if str(s.get("id")) == str(server_id)), None)
        if not s2:
            return jsonify({"success": False, "message": "服务器不存在"})
        s2["komari_uuid"] = uuid
        s2["komari_token"] = node.get("token", "")
        s2["komari_name"] = node.get("name", "")
        s2["komari_added_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        s2["komari_manual"] = True
        for fld, nfld in (("price", "price"), ("currency", "currency"), ("billing_cycle", "billing_cycle"),
                          ("traffic_limit", "traffic_limit"), ("traffic_limit_type", "traffic_limit_type"),
                          ("expired_at", "expired_at"), ("komari_group", "group")):
            if node.get(nfld) is not None:
                s2[fld] = node[nfld]
        save_config_unlocked(cfg)
    return jsonify({"success": True, "message": f"已手动匹配到探针节点「{node.get('name')}」，档案已同步",
                    "uuid": uuid, "name": node.get("name")})

@app.route('/api/komari/deploy_agent/<server_id>', methods=['POST'])
def api_komari_deploy_agent(server_id):
    """给已关联 Komari 的机器安装/重装 agent（不需要重新建节点）"""
    cfg = load_config()
    server = next((s for s in cfg.get("servers", []) if str(s.get("id")) == str(server_id)), None)
    if not server:
        return jsonify({"success": False, "message": "服务器不存在"}), 404
    uuid = server.get("komari_uuid")
    if not uuid:
        return jsonify({"success": False, "message": "该机器尚未关联探针节点，请先加入探针"})

    # 从 Komari 取回 token
    ok, info = komari_api("GET", f"/api/admin/client/{uuid}")
    token = info.get("token") if ok else None
    if not token:
        return jsonify({"success": False, "message": "无法获取节点 token: " + (info.get("error", "") if not ok else "空")})

    name = server.get("komari_name") or server.get("name") or server.get("host")
    task_id = create_task("komari_agent", server_id, name)
    t = threading.Thread(target=komari_install_agent_worker, args=(task_id, server_id, token), daemon=True)
    t.start()
    return jsonify({"success": True, "task_id": task_id,
                    "message": f"正在后台为「{name}」安装探针 Agent（任务 {task_id}）"})

@app.route('/api/komari/archive/<server_id>', methods=['POST'])
def api_komari_archive(server_id):
    """更新服务器档案并同步到 Komari"""
    cfg = load_config()
    server = next((s for s in cfg.get("servers", []) if str(s.get("id")) == str(server_id)), None)
    if not server:
        return jsonify({"success": False, "message": "服务器不存在"}), 404
    data = request.get_json(silent=True) or {}
    allowed = ("price", "currency", "billing_cycle", "traffic_limit", "traffic_limit_type", "expired_at", "komari_name", "komari_group")
    with config_lock:
        cfg = load_config()
        s2 = next((s for s in cfg.get("servers", []) if str(s.get("id")) == str(server_id)), None)
        for fld in allowed:
            if fld in data and s2:
                v = data[fld]
                # 到期日期统一规范为 RFC3339（纯日期补 T00:00:00Z）
                if fld == 'expired_at' and isinstance(v, str) and v.strip() and 'T' not in v:
                    v = v.strip()[:10] + 'T00:00:00Z'
                s2[fld] = v
        save_config_unlocked(cfg)
    uuid = server.get("komari_uuid")
    if uuid:
        ok, resp = komari_api("POST", f"/api/admin/client/{uuid}/edit", build_komari_archive(dict(server, **data)))
        if not ok:
            return jsonify({"success": False, "message": "本地已保存，但同步 Komari 失败: " + resp.get("error", "")})
    return jsonify({"success": True, "message": "档案已保存并同步" if uuid else "档案已保存到本地（尚未加入探针）"})

@app.route('/api/komari/remove/<server_id>', methods=['POST'])
def api_komari_remove(server_id):
    """从 Komari 删除节点 + 卸载 agent"""
    cfg = load_config()
    server = next((s for s in cfg.get("servers", []) if str(s.get("id")) == str(server_id)), None)
    if not server:
        return jsonify({"success": False, "message": "服务器不存在"}), 404
    uuid = server.get("komari_uuid")
    if uuid:
        komari_api("POST", f"/api/admin/client/{uuid}/remove")

    def uninstall_worker():
        c = load_config()
        s = next((x for x in c.get("servers", []) if str(x.get("id")) == str(server_id)), None)
        if not s: return
        runner = SSHRunner(s.get("host"), s.get("port", 22), s.get("user", "root"), s.get("password"), s.get("private_key"), timeout=15)
        try:
            runner.connect()
            runner.run_cmd("systemctl stop komari-agent 2>/dev/null; systemctl disable komari-agent 2>/dev/null; rm -f /opt/komari/agent /etc/systemd/system/komari-agent.service; systemctl daemon-reload; echo OK", timeout=60)
        except Exception:
            pass
        finally:
            runner.close()
    threading.Thread(target=uninstall_worker, daemon=True).start()

    with config_lock:
        cfg = load_config()
        s2 = next((s for s in cfg.get("servers", []) if str(s.get("id")) == str(server_id)), None)
        if s2:
            for fld in ("komari_uuid", "komari_token", "komari_added_at"):
                s2.pop(fld, None)
        save_config_unlocked(cfg)
    return jsonify({"success": True, "message": "已从探针移除，正在后台卸载 Agent"})

# ------------------------------------------------------------------------------
# 实时汇率 (USD/EUR -> CNY), 6小时缓存, 失败回退默认值
# ------------------------------------------------------------------------------
_FX_CACHE = {"time": 0, "rates": {"USD": 7.2, "EUR": 7.8}, "source": "fallback"}

@app.route('/api/fx', methods=['GET'])
def api_fx():
    import time as _t
    now = _t.time()
    if now - _FX_CACHE["time"] < 21600:  # 6h cache
        return jsonify({"success": True, "rates": _FX_CACHE["rates"], "source": _FX_CACHE["source"], "cached": True})
    # 优先: exchangerate-api 开放端点 (无需key)
    for url in (
        "https://open.er-api.com/v6/latest/USD",
        "https://api.frankfurter.app/latest?from=USD&to=CNY,EUR",
    ):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=8) as resp:
                d = json.loads(resp.read().decode("utf-8"))
            rates = d.get("rates") or {}
            cny = rates.get("CNY")
            if cny:
                _FX_CACHE["rates"] = {"USD": float(cny), "EUR": float(cny) / float(rates["EUR"]) if rates.get("EUR") else 7.8}
                _FX_CACHE["time"] = now
                _FX_CACHE["source"] = url.split("/")[2]
                return jsonify({"success": True, "rates": _FX_CACHE["rates"], "source": _FX_CACHE["source"], "cached": False})
        except Exception:
            continue
    return jsonify({"success": True, "rates": _FX_CACHE["rates"], "source": "fallback", "cached": False})

# ------------------------------------------------------------------------------
# Entrypoint
# ------------------------------------------------------------------------------

# ------------------------------------------------------------------------------
# Entrypoint
# ------------------------------------------------------------------------------
if __name__ == '__main__':
    port = int(os.environ.get('PORT', 5001))
    host = os.environ.get('HOST', '0.0.0.0')
    print(f"==================================================================")
    print(f"  多 VPS 集群一键批量安装与巡检控制台 (vps-cluster-manager)")
    print(f"  运行地址: http://127.0.0.1:{port} (监听所有网卡: {host}:{port})")
    print(f"  Paramiko SSH 支持: {'已启用 (原生极速)' if PARAMIKO_AVAILABLE else '未安装 (将自动降级为系统原生 SSH 命令)'}")
    print(f"==================================================================")
    app.run(host=host, port=port, debug=False)
