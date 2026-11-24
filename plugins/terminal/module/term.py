"""PTY 会话管理与 SSH/本机 shell 进程生命周期。

会话与 WebSocket 连接解耦：页面断开后 shell 继续存活（保留会话开启时），
重连时通过 attach 回放输出历史恢复画面，并借一次"缩一行再恢复"制造
SIGWINCH，让 htop/vim 等 TUI 全量重绘。

安全：所有命令以 argv 数组直接 exec（不经 shell）；会话按面板用户名隔离，
一个用户既看不到也附着不到别人的会话。
"""

import asyncio
import errno
import fcntl
import os
import signal
import struct
import subprocess
import termios
import time

from ...errors import AppError
from . import api as A

HIST_CAP = 512 * 1024      # 每会话输出历史上限（字节）
READ_CHUNK = 65536

try:
    import pty as _pty
    _PTY_OK = True
except ImportError:        # 非 Linux
    _PTY_OK = False


def _require_pty():
    if not _PTY_OK:
        raise AppError("当前平台不支持 pty，远程终端仅支持 Linux")


class PtySession:
    """一个 PTY 会话：包装 ssh 客户端或本机登录 shell。"""

    def __init__(self, sid, owner, argv, env=None, cols=120, rows=32,
                 host_id="", title="", kind="host"):
        _require_pty()
        self.sid = sid
        self.owner = owner
        self.host_id = host_id
        self.title = title or sid
        self.kind = kind
        self.cols = max(20, int(cols or 120))
        self.rows = max(4, int(rows or 32))
        self.created = time.time()
        self.hist = bytearray()
        self.ws = None                 # 当前附着的连接（None = 已脱离）
        self.detach = None
        self.closed = False
        self.exit_code = None
        self._pending = bytearray()    # 待写入 PTY 的输入（PTY 写满时排队）
        self._writer_registered = False
        self._on_exit = None

        master, slave = _pty.openpty()
        self._set_winsize(slave)
        envs = dict(os.environ)
        envs.pop("SSHPASS", None)
        envs.update(env or {})
        envs.setdefault("TERM", "xterm-256color")
        envs.setdefault("LANG", os.environ.get("LANG") or "C.UTF-8")
        try:
            self.proc = subprocess.Popen(
                argv, stdin=slave, stdout=slave, stderr=slave,
                env=envs, close_fds=True, start_new_session=True,
                preexec_fn=self._child_setup)
        finally:
            os.close(slave)
        self.master = master
        flags = fcntl.fcntl(master, fcntl.F_GETFL)
        fcntl.fcntl(master, fcntl.F_SETFL, flags | os.O_NONBLOCK)
        self._loop = asyncio.get_event_loop()
        self._loop.add_reader(master, self._on_readable)

    @staticmethod
    def _child_setup():
        """子进程：建立会话并把自己所在的 pty 设为控制终端。

        没有控制终端时 TIOCSWINSZ 不会给前台进程组发 SIGWINCH，
        ssh 就永远不会把新的窗口尺寸转发给远端（vim/htop 会排版错乱）。
        """
        try:
            fcntl.ioctl(0, termios.TIOCSCTTY, 0)
        except OSError:
            pass

    def _set_winsize(self, fd):
        try:
            fcntl.ioctl(fd, termios.TIOCSWINSZ,
                        struct.pack("HHHH", self.rows, self.cols, 0, 0))
        except OSError:
            pass

    # ---- 输出 ----

    def _on_readable(self):
        try:
            data = os.read(self.master, READ_CHUNK)
        except (BlockingIOError, InterruptedError):
            return
        except OSError:
            self._teardown_reader()
            return
        if not data:
            self._teardown_reader()
            return
        self.hist.extend(data)
        if len(self.hist) > HIST_CAP:
            del self.hist[:len(self.hist) - HIST_CAP]
        ws = self.ws
        if ws is not None:
            try:
                ws.send_bytes_sync(data)
            except Exception:
                pass

    def _teardown_reader(self):
        try:
            self._loop.remove_reader(self.master)
        except Exception:
            pass

    # ---- 输入 ----

    def feed(self, data):
        if self.closed or not data:
            return
        self._pending.extend(data)
        self._flush()

    def _flush(self):
        while self._pending:
            try:
                n = os.write(self.master, bytes(self._pending[:READ_CHUNK]))
            except BlockingIOError:
                if not self._writer_registered:
                    try:
                        self._loop.add_writer(self.master, self._flush)
                        self._writer_registered = True
                    except Exception:
                        self._pending.clear()
                return
            except OSError:
                self._pending.clear()
                return
            if n <= 0:
                return
            del self._pending[:n]
        if self._writer_registered:
            try:
                self._loop.remove_writer(self.master)
            except Exception:
                pass
            self._writer_registered = False

    # ---- 尺寸 ----

    def resize(self, cols, rows):
        cols, rows = max(20, int(cols or 20)), max(4, int(rows or 4))
        if cols == self.cols and rows == self.rows:
            return
        self.cols, self.rows = cols, rows
        if not self.closed:
            self._set_winsize(self.master)

    def force_redraw(self):
        """让远端 TUI 全量重绘：改一次尺寸再改回来，各触发一次 SIGWINCH。"""
        if self.closed:
            return
        self._set_winsize_rc(self.cols, max(2, self.rows - 1))

        async def _restore():
            await asyncio.sleep(0.15)
            if not self.closed:
                self._set_winsize_rc(self.cols, self.rows)
        try:
            asyncio.ensure_future(_restore())
        except Exception:
            self._set_winsize_rc(self.cols, self.rows)

    def _set_winsize_rc(self, cols, rows):
        try:
            fcntl.ioctl(self.master, termios.TIOCSWINSZ,
                        struct.pack("HHHH", int(rows), int(cols), 0, 0))
        except OSError:
            pass

    # ---- 状态 ----

    def alive(self):
        return (not self.closed) and self.proc.poll() is None

    def attach(self, ws):
        self.ws = ws
        self.detach = None

    def detach_ws(self, ws=None):
        if ws is not None and self.ws is not ws:
            return
        if self.ws is not None:
            self.ws = None
            self.detach = time.time()

    def snapshot(self):
        return {
            "id": self.sid, "host_id": self.host_id, "kind": self.kind,
            "title": self.title, "cols": self.cols, "rows": self.rows,
            "attached": self.ws is not None,
            "detached_for": int(time.time() - self.detach) if self.detach else 0,
            "created": int(self.created),
        }

    def close(self, force=False):
        if self.closed:
            return
        self.closed = True
        self._teardown_reader()
        if self._writer_registered:
            try:
                self._loop.remove_writer(self.master)
            except Exception:
                pass
            self._writer_registered = False
        try:
            if force:
                os.killpg(self.proc.pid, signal.SIGKILL)
            else:
                os.killpg(self.proc.pid, signal.SIGHUP)
        except (ProcessLookupError, PermissionError, OSError):
            pass
        try:
            self.proc.terminate()
        except OSError:
            pass
        try:
            os.close(self.master)
        except OSError:
            pass


class SessionManager:
    """进程级会话表（单例）。进程重启即全部丢失——PTY 的固有限制。"""

    def __init__(self):
        self._sessions = {}
        self._seq = 0
        self._reaper = None

    # ---- 生命周期 ----

    def _next_id(self):
        self._seq += 1
        return "t%x%s" % (int(time.time() * 1000) % 0xFFFFFFF, "%03d" % self._seq)

    def _ensure_reaper(self):
        if self._reaper and not self._reaper.done():
            return
        self._reaper = asyncio.ensure_future(self._reap_loop())

    async def _reap_loop(self):
        while True:
            await asyncio.sleep(30)
            cfg = A.get_settings()
            if not cfg.get("persist"):
                continue
            grace = cfg.get("grace_sec") or 600
            now = time.time()
            for sid, s in list(self._sessions.items()):
                if s.ws is None and s.detach and now - s.detach > grace:
                    self.kill(sid, force=True)
                elif not s.alive():
                    self._forget(sid)

    # ---- 创建/查询 ----

    def create(self, owner, kind="host", host_id="", cols=120, rows=32, shell=""):
        self._ensure_reaper()
        if kind == "local":
            if not A.get_settings().get("allow_local"):
                raise AppError("本机终端已在插件设置中关闭")
            argv, env, title = A.local_shell_argv(shell), {}, "本机"
            host_id = ""
        else:
            argv, env, rec = A.build_connection(host_id, cols, rows, shell)
            title = rec.get("name") or rec.get("host") or "远程"
        sid = self._next_id()
        sess = PtySession(sid, owner, argv, env=env, cols=cols, rows=rows,
                          host_id=host_id, title=title, kind=kind)
        self._sessions[sid] = sess
        asyncio.ensure_future(self._watch(sess))
        return sess

    async def _watch(self, sess):
        """子进程退出后通知前端并回收会话表项。"""
        while not sess.closed:
            await asyncio.sleep(0.5)
            code = sess.proc.poll()
            if code is None:
                continue
            sess.exit_code = code
            # 进程刚退出时 PTY 里可能还留着尾部输出：先排干再回收，
            # 否则 close() 立刻注销 reader 会丢掉最后几行（退出提示/报错）。
            await asyncio.sleep(0.15)
            self._drain(sess)
            ws = sess.ws
            if ws is not None:
                try:
                    ws.send_control({"type": "exit", "code": code})
                except Exception:
                    pass
            await asyncio.sleep(0.15)
            self._forget(sess.sid)
            return

    @staticmethod
    def _drain(sess, limit=1 << 20):
        """同步排干 PTY 剩余输出（进入事件循环前的一次性收尾）。"""
        total = 0
        while total < limit:
            try:
                chunk = os.read(sess.master, READ_CHUNK)
            except (BlockingIOError, InterruptedError, OSError):
                return
            if not chunk:
                return
            sess.hist.extend(chunk)
            total += len(chunk)
            ws = sess.ws
            if ws is not None:
                try:
                    ws.send_bytes_sync(chunk)
                except Exception:
                    pass
        if len(sess.hist) > HIST_CAP:
            del sess.hist[:len(sess.hist) - HIST_CAP]

    def all_sessions(self):
        """全部用户的会话快照（CLI 运维视角；Web 侧仍按用户过滤）。"""
        out = []
        for s in list(self._sessions.values()):
            snap = s.snapshot()
            snap["owner"] = s.owner
            out.append(snap)
        return out

    def _forget(self, sid):
        s = self._sessions.pop(sid, None)
        if s is not None and not s.closed:
            s.close(force=True)

    def get(self, sid):
        return self._sessions.get(sid)

    def require(self, sid, owner):
        s = self._sessions.get(sid)
        if not s or s.owner != owner:
            raise AppError("会话不存在或不属于当前用户")
        return s

    def list(self, owner):
        out = [s.snapshot() for s in self._sessions.values() if s.owner == owner]
        out.sort(key=lambda x: x["created"])
        return out

    def kill(self, sid, force=False):
        s = self._sessions.get(sid)
        if not s:
            return False
        s.close(force=force)
        self._sessions.pop(sid, None)
        return True

    def kill_user_sessions_for_host(self, host_id):
        for sid, s in list(self._sessions.items()):
            if s.host_id == host_id and s.kind != "local":
                self.kill(sid)

    def close_all(self):
        for sid in list(self._sessions):
            self.kill(sid, force=True)


_MANAGER = None


def manager():
    global _MANAGER
    if _MANAGER is None:
        _MANAGER = SessionManager()
    return _MANAGER
