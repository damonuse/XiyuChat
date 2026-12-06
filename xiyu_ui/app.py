"""戏语 · 主窗口与程序入口。"""
import ctypes
import os
import queue
import sys
import threading
import tkinter as tk
from tkinter import ttk, messagebox

from xiyu_core import paths, storage, llm, engine, memory, updater
from .chat_view import ChatView
from .dialogs import SettingsWindow, CharacterDialog, MemoryWindow
from .theme import (C_BG, C_CARD, C_TEXT, C_TEXT_SUB, C_LINE, C_ACCENT, C_ACCENT_SOFT,
                    C_DANGER, C_BANNER, C_BANNER_SUB, FONT_FAMILY, font, avatar_color,
                    round_rect)
from .widgets import RoundButton, ui_call, ui_pump_start

PLACEHOLDER = "说点什么…   想强行设定剧情？用【】或[]括起来，角色必须信"

# 由 main() 根据启动参数设置：真 = 开机自启，直接进托盘不弹窗口
START_HIDDEN = False


class App:
    def __init__(self, root, scale=1.0):
        self.root = root
        self.scale = scale
        ui_pump_start(root)          # 跨线程界面回调的唯一入口，必须在主线程起
        self.cfg = storage.load_config()
        self._key_error = ""
        try:
            self.api_key = storage.load_api_key()
        except Exception as e:
            self.api_key = ""
            self._key_error = str(e)
        self.chars = storage.load_characters()
        self.sessions = storage.load_sessions()
        self.loaded = {}          # session_id -> messages
        self.current = None
        self.rounds = {}          # session_id -> {token, pending, chan}
        self.q = queue.Queue()
        self._gen = 0
        self._placeholder_on = False
        self.memory_cache = {}
        self.marks = {}
        self._summarizing = set()
        self.ui_q = queue.Queue()      # 托盘线程 → 主线程
        self.tray = None
        self._quick_win = None
        self._really_close = False
        self.update_info = None
        self._updating = False

        self._sanitize()
        self._build()
        self._refresh_sidebar()
        self._update_header()
        self._restore_last()

        self.root.bind("<F2>", lambda e: self._open_settings())
        self.root.bind("<Escape>", lambda e: self._hide_to_tray() if self._tray_mode() else None)
        self.root.after(60, self._poll)
        self.root.after(150, self._first_run_check)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self._start_tray()
        self.root.after(2500, self._auto_check_update)

    # ================= 数据整理 =================
    def _char(self, cid):
        for c in self.chars:
            if c["id"] == cid:
                return c
        return None

    def _session(self, sid):
        for s in self.sessions:
            if s["id"] == sid:
                return s
        return None

    def _sanitize(self):
        valid = {c["id"] for c in self.chars}
        keep = []
        for s in self.sessions:
            if s.get("type") == "group":
                s["member_ids"] = [m for m in s.get("member_ids", []) if m in valid]
                if len(s["member_ids"]) >= 2:
                    keep.append(s)
            elif s.get("single_char_id") in valid:
                keep.append(s)
        self.sessions = keep
        for s in self.chars:
            pass
        storage.save_sessions(self.sessions)

    # ================= 界面 =================
    def _build(self):
        root = self.root
        root.configure(bg=C_BG)

        # 顶部标题栏
        banner = tk.Frame(root, bg=C_BANNER, height=int(64 * self.scale))
        banner.pack(fill="x")
        self.banner = banner
        banner.pack_propagate(False)
        tk.Label(banner, text="戏 语", bg=C_BANNER, fg="#FFFFFF",
                 font=font(20, bold=True)).pack(side="left", padx=(22, 10))
        tk.Label(banner, text="AI 角色扮演 · 多角色群聊",
                 bg=C_BANNER, fg=C_BANNER_SUB, font=font(9)).pack(side="left", pady=(6, 0))
        RoundButton(banner, "设置 (F2)", self._open_settings, bg="#2E3442", hover="#3B4252",
                    parent_bg=C_BANNER, height=30, padx=14).pack(side="right", padx=18)

        # 新版本提示条（默认不显示）
        self.upd_bar = tk.Frame(root, bg="#FFF6E5", height=int(34 * self.scale))
        self.upd_bar.pack_propagate(False)
        self.upd_label = tk.Label(self.upd_bar, text="", bg="#FFF6E5", fg="#8A5B00",
                                  font=font(9), anchor="w", cursor="hand2")
        self.upd_label.pack(side="left", padx=18)
        self.upd_label.bind("<Button-1>", lambda e: self._update_now())
        self.upd_close = tk.Label(self.upd_bar, text="×", bg="#FFF6E5", fg="#8A5B00",
                                  font=font(11), cursor="hand2")
        self.upd_close.pack(side="right", padx=14)
        self.upd_close.bind("<Button-1>", lambda e: self.upd_bar.pack_forget())

        # 工具栏
        tool = tk.Frame(root, bg=C_BG)
        tool.pack(fill="x", padx=18, pady=(12, 10))
        RoundButton(tool, "＋ 创建角色", self._create_character, bg=C_ACCENT,
                    height=36, padx=20, parent_bg=C_BG).pack(side="left")
        RoundButton(tool, "新建群聊", self._create_group, bg=C_CARD, fg=C_ACCENT,
                    hover=C_ACCENT_SOFT, outline=C_LINE, height=36, padx=16,
                    parent_bg=C_BG).pack(side="left", padx=(10, 0))
        self.lbl_model = tk.Label(tool, text="", bg=C_BG, fg=C_TEXT_SUB, font=font(9))
        self.lbl_model.pack(side="right")
        self._refresh_model_label()

        # 主体
        body = tk.Frame(root, bg=C_BG)
        body.pack(fill="both", expand=True, padx=18, pady=(0, 14))

        # 左侧
        side = tk.Frame(body, bg=C_CARD, width=int(246 * self.scale),
                        highlightthickness=1, highlightbackground=C_LINE)
        side.pack(side="left", fill="y")
        side.pack_propagate(False)

        side_head = tk.Frame(side, bg=C_CARD)
        side_head.pack(fill="x", padx=14, pady=(12, 6))
        tk.Label(side_head, text="角色 / 会话", bg=C_CARD, fg=C_TEXT_SUB,
                 font=font(9, bold=True)).pack(side="left")
        self.lbl_count = tk.Label(side_head, text="", bg=C_CARD, fg=C_TEXT_SUB, font=font(9))
        self.lbl_count.pack(side="right")

        holder = tk.Frame(side, bg=C_CARD)
        holder.pack(fill="both", expand=True)
        self.side_canvas = tk.Canvas(holder, bg=C_CARD, highlightthickness=0, bd=0)
        self.side_sb = ttk.Scrollbar(holder, orient="vertical", command=self.side_canvas.yview)
        self.side_canvas.configure(yscrollcommand=self.side_sb.set)
        self.side_sb.pack(side="right", fill="y")
        self.side_canvas.pack(side="left", fill="both", expand=True)
        self.side_inner = tk.Frame(self.side_canvas, bg=C_CARD)
        self.side_window = self.side_canvas.create_window(0, 0, window=self.side_inner, anchor="nw")
        self.side_inner.bind("<Configure>", lambda e: self.side_canvas.configure(
            scrollregion=self.side_canvas.bbox("all")))
        self.side_canvas.bind("<Configure>", lambda e: self.side_canvas.itemconfigure(
            self.side_window, width=e.width))
        self.side_canvas.bind("<MouseWheel>", self._on_side_wheel)

        side_foot = tk.Frame(side, bg=C_CARD)
        side_foot.pack(fill="x", padx=10, pady=10)
        self.btn_edit = RoundButton(side_foot, "编辑", self._edit_current, bg="#F0F2F6",
                                    fg=C_TEXT, hover="#E6E9F0", height=30, padx=14,
                                    parent_bg=C_CARD)
        self.btn_edit.pack(side="left", expand=True, fill="x", padx=(0, 4))
        self.btn_del = RoundButton(side_foot, "删除", self._delete_current, bg="#FCEDEC",
                                   fg="#B0413C", hover="#F8DBD9", height=30, padx=14,
                                   parent_bg=C_CARD)
        self.btn_del.pack(side="left", expand=True, fill="x", padx=(4, 0))

        # 右侧
        chat = tk.Frame(body, bg=C_CARD, highlightthickness=1, highlightbackground=C_LINE)
        chat.pack(side="left", fill="both", expand=True, padx=(12, 0))

        head = tk.Frame(chat, bg=C_CARD, height=58)
        head.pack(fill="x")
        head.pack_propagate(False)
        hleft = tk.Frame(head, bg=C_CARD)
        hleft.pack(side="left", padx=18, pady=9)
        self.lbl_title = tk.Label(hleft, text="戏 语", bg=C_CARD, fg=C_TEXT,
                                  font=font(13, bold=True), anchor="w")
        self.lbl_title.pack(anchor="w")
        self.lbl_sub = tk.Label(hleft, text="", bg=C_CARD, fg=C_TEXT_SUB,
                                font=font(9), anchor="w")
        self.lbl_sub.pack(anchor="w")
        self.btn_memory = RoundButton(head, "记忆", self._open_memory, bg="#F0F2F6",
                                      fg=C_TEXT, hover="#E6E9F0", height=28, padx=12,
                                      parent_bg=C_CARD)
        self.btn_memory.pack(side="right", padx=(0, 16))
        self.lbl_state = tk.Label(head, text="", bg=C_CARD, fg=C_TEXT_SUB,
                                  font=font(9), anchor="e")
        self.lbl_state.pack(side="right", padx=(0, 10))
        tk.Frame(chat, bg=C_LINE, height=1).pack(fill="x")

        self.chat_view = ChatView(chat)
        self.chat_view.pack(fill="both", expand=True)

        # 输入区
        ia = tk.Frame(chat, bg=C_CARD)
        ia.pack(fill="x", padx=14, pady=(8, 4))
        box = tk.Frame(ia, bg=C_CARD, highlightthickness=1, highlightbackground=C_LINE,
                       highlightcolor="#C7D2EC")
        box.pack(fill="x")
        # 输入框左边的「＋」：点开是几个常用动作，撤回上一条就在这里
        self.btn_more = RoundButton(box, "＋", self._more_menu, bg="#EEF1F7", fg=C_TEXT,
                                    height=32, padx=10, parent_bg=C_CARD)
        self.btn_more.pack(side="left", padx=(8, 0), pady=10, anchor="s")
        self.txt_input = tk.Text(box, height=3, wrap="word", bd=0, relief="flat",
                                 bg=C_CARD, fg=C_TEXT, insertbackground=C_TEXT,
                                 font=font(11), padx=12, pady=8, undo=True)
        self.txt_input.pack(side="left", fill="both", expand=True)
        self.btn_send = RoundButton(box, "发送", self._send, bg=C_ACCENT, height=32,
                                    padx=18, parent_bg=C_CARD)
        self.btn_send.pack(side="right", padx=8, pady=10, anchor="s")

        self.txt_input.bind("<FocusIn>", self._on_focus_in)
        self.txt_input.bind("<FocusOut>", self._on_focus_out)
        self.txt_input.bind("<Return>", self._on_return)
        self._set_placeholder()

        hint = tk.Frame(chat, bg=C_CARD)
        hint.pack(fill="x", padx=16, pady=(0, 10))
        tk.Label(hint, text="Enter 发送 · Shift+Enter 换行 · Ctrl+Z 撤销输入 · ＋ 里可撤回上一条 · F2 设置",
                 bg=C_CARD, fg="#AEB5C2", font=font(8)).pack(side="left")
        self.lbl_input_tip = tk.Label(hint, text="", bg=C_CARD, fg=C_DANGER, font=font(8))
        self.lbl_input_tip.pack(side="right")

    # ================= 输入框 =================
    def _set_placeholder(self):
        self.txt_input.delete("1.0", "end")
        self.txt_input.insert("1.0", PLACEHOLDER)
        self.txt_input.configure(fg="#AEB5C2")
        self._placeholder_on = True

    def _on_focus_in(self, _e):
        if self._placeholder_on:
            self.txt_input.delete("1.0", "end")
            self.txt_input.configure(fg=C_TEXT)
            self._placeholder_on = False

    def _on_focus_out(self, _e):
        if not self.txt_input.get("1.0", "end").strip():
            self._set_placeholder()

    def _on_return(self, event):
        if event.state & 0x0001:      # Shift
            return None
        self._send()
        return "break"

    def _take_input(self):
        if self._placeholder_on:
            return "", True
        return self.txt_input.get("1.0", "end").strip(), False

    # ================= 侧栏 =================
    def _on_side_wheel(self, event):
        self.side_canvas.yview_scroll(int(-event.delta / 120) * 3, "units")

    def _bind_side_wheel(self, w):
        w.bind("<MouseWheel>", self._on_side_wheel)
        for c in w.winfo_children():
            self._bind_side_wheel(c)

    def _refresh_sidebar(self):
        for w in self.side_inner.winfo_children():
            w.destroy()
        self.lbl_count.configure(text=("%d" % len(self.sessions)) if self.sessions else "")
        self.btn_edit.set_enabled(self.current is not None)
        self.btn_del.set_enabled(self.current is not None)

        if not self.sessions:
            box = tk.Frame(self.side_inner, bg=C_CARD)
            box.pack(fill="x", pady=(70, 0), padx=16)
            tk.Label(box, text="还没有角色", bg=C_CARD, fg=C_TEXT,
                     font=font(11, bold=True)).pack()
            tk.Label(box, text="点击上方的「＋ 创建角色」\n填写名字、人设和开场白\n就能开始对话",
                     bg=C_CARD, fg=C_TEXT_SUB, font=font(9), justify="center").pack(pady=(8, 0))
            self._bind_side_wheel(self.side_inner)
            self.side_canvas.yview_moveto(0)
            return

        ordered = sorted(self.sessions, key=lambda s: -s.get("created_at", 0))
        for s in ordered:
            self._make_item(s)
        self._bind_side_wheel(self.side_inner)
        self.side_canvas.yview_moveto(0)

    def _make_item(self, s):
        selected = (s["id"] == self.current)
        bg = C_ACCENT_SOFT if selected else C_CARD
        item = tk.Frame(self.side_inner, bg=bg, cursor="hand2")
        item.pack(fill="x", padx=8, pady=2)

        av = tk.Canvas(item, width=30, height=30, bg=bg, highlightthickness=0, bd=0)
        av.pack(side="left", padx=(6, 8), pady=8)
        color = avatar_color(s.get("name", ""))
        av.create_oval(1, 1, 29, 29, fill=color, outline="")
        av.create_text(15, 15, text=(s.get("name", "")[:1] or "角"), fill="#FFFFFF",
                       font=(FONT_FAMILY, 11, "bold"))

        txt = tk.Frame(item, bg=bg)
        txt.pack(side="left", fill="x", expand=True, pady=8)
        name_lbl = tk.Label(txt, text=s.get("name", "未命名"), bg=bg,
                            fg=C_ACCENT if selected else C_TEXT,
                            font=font(10, bold=selected), anchor="w")
        name_lbl.pack(fill="x", anchor="w")
        if s.get("type") == "group":
            sub = "群聊 · %d 位角色" % len(s.get("member_ids", []))
        else:
            sub = "私聊角色"
        sub_lbl = tk.Label(txt, text=sub, bg=bg, fg=C_TEXT_SUB, font=font(8), anchor="w")
        sub_lbl.pack(fill="x", anchor="w")

        def on_enter(_e, it=item):
            if s["id"] != self.current:
                self._paint_item(it, "#F4F6FB", C_TEXT)

        def on_leave(_e, it=item):
            if s["id"] != self.current:
                self._paint_item(it, C_CARD, None)
            else:
                self._paint_item(it, C_ACCENT_SOFT, C_ACCENT)

        item.bind("<Enter>", on_enter)
        item.bind("<Leave>", on_leave)
        for w in (item, av, txt, name_lbl, sub_lbl):
            w.bind("<Button-1>", lambda e, sid=s["id"]: self.open_session(sid))
        self._bind_side_wheel(item)

    def _paint_item(self, item, bg, name_fg):
        for w in item.winfo_children():
            try:
                w.configure(bg=bg)
            except Exception:
                pass
        for w in item.winfo_children():
            if isinstance(w, tk.Frame) and w.winfo_children():
                for c in w.winfo_children():
                    try:
                        c.configure(bg=bg)
                    except Exception:
                        pass
                if name_fg:
                    w.winfo_children()[0].configure(fg=name_fg)

    # ================= 会话 =================
    def _update_header(self):
        sid = self.current
        if not sid:
            self.lbl_title.configure(text="戏 语")
            self.lbl_sub.configure(text="选择一个角色开始对话，或点击上方「＋ 创建角色」")
            return
        s = self._session(sid)
        if not s:
            return
        self.lbl_title.configure(text=s.get("name", "会话"))
        names = []
        for cid in s.get("member_ids", []):
            c = self._char(cid)
            if c:
                names.append(c.get("name", ""))
        if s.get("type") == "group":
            self.lbl_sub.configure(text="群聊 · " + "、".join(names))
        else:
            self.lbl_sub.configure(text="与 %s 的对话" % (names[0] if names else s.get("name", "")))

    def _restore_last(self):
        last = self.cfg.get("last_session")
        if last and self._session(last):
            self.open_session(last)
            return
        if self.sessions:
            self.open_session(sorted(self.sessions, key=lambda s: -s.get("created_at", 0))[0]["id"])

    def open_session(self, sid):
        s = self._session(sid)
        if not s:
            return
        self.current = sid
        if sid not in self.loaded:
            self.loaded[sid] = storage.load_messages(sid)
        char_map = {c["id"]: c for c in self.chars}
        hint = "群聊开始后，每位角色会依次发言" if s.get("type") == "group" else None
        self.chat_view.set_conversation(s, self.loaded[sid], char_map, empty_hint=hint)
        st = self.rounds.get(sid)
        if st:
            self.chat_view.set_thinking(st.get("chan") or "角色")
        self._update_header()
        self._refresh_sidebar()
        self._sync_input()
        self.cfg["last_session"] = sid
        try:
            storage.save_config(self.cfg)
        except Exception:
            pass

    def _sync_input(self):
        busy = self.current in self.rounds
        self.btn_send.set_enabled(bool(self.current) and not busy)
        self.lbl_state.configure(text="正在生成回复…" if busy else "")
        self.lbl_input_tip.configure(text="")

    # ================= 创建 / 编辑 / 删除 =================
    def _create_character(self):
        dlg = CharacterDialog(self.root, self.chars)
        self.root.wait_window(dlg)
        if getattr(dlg, "bulk", None):
            self._bulk_import(dlg.bulk, getattr(dlg, "group_world", ""))
            return
        data = dlg.result
        if not data:
            return
        if data.get("kind") == "group":
            self._do_create_group(data)
            return

        ch = storage.new_character(data["name"], data["greeting"], data["prompt"],
                                   data.get("world", ""), data.get("advanced", False))
        self.chars.append(ch)
        storage.save_characters(self.chars)
        s = storage.new_single_session(ch)
        self.sessions.append(s)
        storage.save_sessions(self.sessions)
        msgs = [storage.make_message("character", ch["greeting"], ch["id"], ch["name"])]
        storage.save_messages(s["id"], msgs)
        self.loaded[s["id"]] = msgs
        self._refresh_sidebar()
        self.open_session(s["id"])
        self.lbl_input_tip.configure(text="已创建「%s」" % ch["name"])

    def _bulk_import(self, items, world=""):
        """一次导入多个角色；两个以上且带 world 的，直接建好群聊并打开。"""
        created = []
        for d in items:
            ch = storage.new_character(d["name"], d["greeting"], d["persona"],
                                       d["world"], bool(d["world"]))
            self.chars.append(ch)
            created.append(ch)
        storage.save_characters(self.chars)
        if not created:
            return
        if len(created) >= 2:
            world = (world or "").strip()
            first_line = world.splitlines()[0].strip() if world else ""
            name = first_line[:18] or ("群聊 · " + created[0]["name"] + " 等 %d 人" % len(created))
            self._do_create_group({"kind": "group", "name": name,
                                   "member_ids": [c["id"] for c in created], "scene": world})
            self.lbl_input_tip.configure(text="已导入 %d 个角色，群聊「%s」建好了" % (len(created), name))
            return
        ch = created[0]
        s = storage.new_single_session(ch)
        self.sessions.append(s)
        storage.save_sessions(self.sessions)
        msgs = [storage.make_message("character", ch["greeting"], ch["id"], ch["name"])]
        storage.save_messages(s["id"], msgs)
        self.loaded[s["id"]] = msgs
        self._refresh_sidebar()
        self.open_session(s["id"])
        self.lbl_input_tip.configure(text="已创建「%s」" % ch["name"])

    def _create_group(self):
        dlg = CharacterDialog(self.root, self.chars, group_mode=True)
        self.root.wait_window(dlg)
        if dlg.result and dlg.result.get("kind") == "group":
            self._do_create_group(dlg.result)

    def _do_create_group(self, data):
        s = storage.new_group_session(data["name"], data["member_ids"])
        s["scene"] = data.get("scene", "")
        self.sessions.append(s)
        storage.save_sessions(self.sessions)
        msgs = []
        if s["scene"]:
            msgs.append({"role": "notice", "content": "场景 · " + s["scene"],
                         "speaker_id": "", "speaker_name": "", "ts": 0})
        for cid in s["member_ids"]:
            c = self._char(cid)
            if c and c.get("greeting"):
                msgs.append(storage.make_message("character", c["greeting"], c["id"], c["name"]))
        storage.save_messages(s["id"], msgs)
        self.loaded[s["id"]] = msgs
        self._refresh_sidebar()
        self.open_session(s["id"])

    def _edit_current(self):
        sid = self.current
        if not sid:
            return
        s = self._session(sid)
        if not s:
            return
        if s.get("type") == "group":
            messagebox.showinfo("提示", "群聊房间暂不支持直接编辑，可删除后在「新建群聊」里重建。",
                                parent=self.root)
            return
        ch = self._char(s.get("single_char_id"))
        if not ch:
            return
        dlg = CharacterDialog(self.root, self.chars, edit=ch)
        self.root.wait_window(dlg)
        data = dlg.result
        if not data:
            return
        ch.update({
            "name": data["name"],
            "greeting": data["greeting"],
            "prompt": data["prompt"],
            "advanced": data.get("advanced", False),
            "world": data.get("world", ""),
        })
        s["name"] = ch["name"]
        storage.save_characters(self.chars)
        storage.save_sessions(self.sessions)
        msgs = self.loaded.get(sid, [])
        if len(msgs) == 1 and msgs[0].get("role") == "character":
            msgs[0]["content"] = ch["greeting"]
            msgs[0]["speaker_name"] = ch["name"]
            storage.save_messages(sid, msgs)
        char_map = {c["id"]: c for c in self.chars}
        self.chat_view.set_conversation(s, msgs, char_map)
        self._update_header()
        self._refresh_sidebar()

    def _delete_current(self):
        sid = self.current
        if not sid:
            return
        s = self._session(sid)
        if not s:
            return
        if s.get("type") == "group":
            if not messagebox.askyesno("删除群聊", "确定删除群聊「%s」及其聊天记录吗？"
                                       % s.get("name", ""), parent=self.root):
                return
            self.sessions = [x for x in self.sessions if x["id"] != sid]
            storage.delete_chat(sid)
            memory.delete(sid)
            self.loaded.pop(sid, None)
        else:
            ch = self._char(s.get("single_char_id"))
            name = ch.get("name", "") if ch else s.get("name", "")
            if not messagebox.askyesno("删除角色",
                                       "确定删除角色「%s」吗？\n它的人设资料和私聊记录都会一起删除。"
                                       % name, parent=self.root):
                return
            if ch:
                self.chars = [c for c in self.chars if c["id"] != ch["id"]]
                storage.save_characters(self.chars)
            for g in list(self.sessions):
                if g.get("type") == "group" and ch and ch["id"] in g.get("member_ids", []):
                    g["member_ids"] = [m for m in g["member_ids"] if m != ch["id"]]
                    if len(g["member_ids"]) < 2:
                        self.sessions = [x for x in self.sessions if x["id"] != g["id"]]
                        storage.delete_chat(g["id"])
                        memory.delete(g["id"])
                        self.loaded.pop(g["id"], None)
                        self.rounds.pop(g["id"], None)
            self.sessions = [x for x in self.sessions if x["id"] != sid]
            storage.delete_chat(sid)
            memory.delete(sid)
            self.loaded.pop(sid, None)

        storage.save_sessions(self.sessions)
        self.rounds.pop(sid, None)
        self.current = None
        self._refresh_sidebar()
        self.chat_view.set_conversation(None, [], {})
        self._update_header()
        self._sync_input()
        if self.sessions:
            self.open_session(sorted(self.sessions, key=lambda s: -s.get("created_at", 0))[0]["id"])

    # ================= 设置 =================
    def _refresh_model_label(self):
        base = (self.cfg.get("base_url") or "").split("//")[-1].split("/")[0]
        self.lbl_model.configure(text="%s · %s" % (self.cfg.get("model", "未配置"), base or "未配置"))

    def _open_settings(self):
        try:
            self.root.grab_release()
        except Exception:
            pass
        self._dir_before_settings = paths.DATA_DIR
        SettingsWindow(self.root, self.cfg, self.api_key, first_run=False,
                       on_saved=self._on_settings_saved)

    def _on_settings_saved(self, cfg):
        old_dir = getattr(self, "_dir_before_settings", paths.DATA_DIR)
        self.cfg = cfg
        self.api_key = self._read_key()
        self._refresh_model_label()
        if old_dir != paths.DATA_DIR:
            self._reload_all()
            self.lbl_input_tip.configure(text="数据目录已切换")
        else:
            self.lbl_input_tip.configure(text="设置已保存")

    def _reload_all(self):
        """数据目录变化后重新读取全部数据并刷新界面。"""
        self.cfg = storage.load_config()
        self.api_key = self._read_key()
        self.chars = storage.load_characters()
        self.sessions = storage.load_sessions()
        self.loaded = {}
        self.memory_cache = {}
        self.marks = {}
        self.rounds = {}
        self.current = None
        self._sanitize()
        self._refresh_sidebar()
        self._refresh_model_label()
        self._update_header()
        self._restore_last()

    def _read_key(self):
        """统一入口：读不出来时记住错误，交给界面提示，而不是静默当成空。"""
        self._key_error = ""
        try:
            return storage.load_api_key()
        except Exception as e:
            self._key_error = str(e)
            return ""

    def _first_run_check(self):
        if self.cfg.get("onboarded") and self.api_key:
            return
        if self._key_error:
            # 文件在、但解不开（换过用户、换过机器、DPAPI 附加熵变了）
            messagebox.showwarning(
                "API Key 读不出来",
                "%s\n\n原来的密文已经改名保留为 secret.bin.unreadable-时间戳，"
                "没有覆盖。请在设置里重新填一次 Key。" % self._key_error,
                parent=self.root)
        self._dir_before_settings = paths.DATA_DIR
        SettingsWindow(self.root, self.cfg, self.api_key, first_run=True,
                       on_saved=self._on_settings_saved)

    # ================= 发送与回复 =================
    def _more_menu(self):
        m = tk.Menu(self.root, tearoff=0)
        m.add_command(label="撤回上一条（连同它的回复一起删）", command=self._undo_last)
        m.add_command(label="撤销刚才的输入（退格历史）",
                      command=lambda: self._safe_input_undo())
        m.add_command(label="清空输入框", command=self._clear_input)
        try:
            x = self.btn_more.winfo_rootx()
            y = self.btn_more.winfo_rooty() - 6
            m.tk_popup(x, y)
        finally:
            m.grab_release()

    def _safe_input_undo(self):
        try:
            self.txt_input.edit_undo()
            self._placeholder_on = False
            self.txt_input.configure(fg=C_TEXT)
        except Exception:
            self.lbl_input_tip.configure(text="没有可以撤销的输入了")

    def _clear_input(self):
        self.txt_input.delete("1.0", "end")
        self._set_placeholder()

    def _undo_last(self):
        """撤回：把自己最后发的那句连同它引出的角色回复一起删掉，并把这句放回输入框。"""
        sid = self.current
        if not sid:
            self.lbl_input_tip.configure(text="先在左侧选一个会话")
            return
        if sid in self.rounds:
            self.lbl_input_tip.configure(text="这一轮还在生成，等回复完再撤回")
            return
        msgs = self.loaded.get(sid, [])
        idx = -1
        for i in range(len(msgs) - 1, -1, -1):
            if msgs[i].get("role") == "user":
                idx = i
                break
        if idx < 0:
            self.lbl_input_tip.configure(text="这条会话里还没有你发过的话")
            return
        cut = msgs[idx:]
        del msgs[idx:]
        try:
            storage.save_messages(sid, msgs)
        except Exception:
            pass
        s = self._session(sid)
        char_map = {c["id"]: c for c in self.chars}
        self.chat_view.set_conversation(s, msgs, char_map)
        text = (cut[0].get("content") or "") if cut else ""
        if text:
            self.txt_input.delete("1.0", "end")
            self.txt_input.insert("1.0", text)
            self._placeholder_on = False
            self.txt_input.configure(fg=C_TEXT)
        self.lbl_input_tip.configure(
            text="已撤回 %d 条消息，原话放回输入框，改完再发" % len(cut))

    def _send(self):
        sid = self.current
        if not sid:
            self.lbl_input_tip.configure(text="请先在左侧选择或创建一个角色")
            return
        if sid in self.rounds:
            return
        if not self.api_key:
            self._open_settings()
            return
        text, is_empty = self._take_input()
        if is_empty or not text:
            return
        s = self._session(sid)
        targets = [self._char(s.get("single_char_id"))] if s.get("type") == "single" \
            else [self._char(cid) for cid in s.get("member_ids", [])]
        targets = [c for c in targets if c]
        if not targets:
            self.lbl_input_tip.configure(text="这个会话没有可用角色")
            return

        msg = storage.make_message("user", text)
        self._add_msg(sid, msg)
        self.txt_input.delete("1.0", "end")
        self._placeholder_on = False
        self.txt_input.configure(fg=C_TEXT)
        self._gen += 1
        self.rounds[sid] = {"token": self._gen, "pending": targets, "chan": ""}
        self._sync_input()
        self._next_reply(sid)

    def _build_ctx(self, sid, ch):
        s = self._session(sid)
        history = list(self.loaded.get(sid, []))
        user_text = ""
        if s.get("type") == "single":
            if history and history[-1].get("role") == "user":
                user_text = history[-1].get("content", "")
                history = history[:-1]
        mem = self._get_memory(sid) if self.cfg.get("memory_enabled", True) else ""
        return engine.build_messages(s, ch, history, user_text, self.cfg, self.chars,
                                     memory_text=mem)

    # ---------------- 长期记忆 ----------------
    def _get_memory(self, sid):
        if sid not in self.memory_cache:
            self.memory_cache[sid] = memory.load(sid)
        return self.memory_cache[sid]

    def _save_memory(self, sid, text):
        self.memory_cache[sid] = text
        try:
            memory.save(sid, text)
        except Exception as e:
            messagebox.showerror("保存失败", str(e), parent=self.root)
            return
        self.marks[sid] = len(self.loaded.get(sid, []))

    def _role_names(self, sid):
        s = self._session(sid)
        names = []
        if not s:
            return names
        for cid in s.get("member_ids", []) or [s.get("single_char_id")]:
            c = self._char(cid)
            if c:
                names.append(c.get("name", ""))
        return names

    def _maybe_summarize(self, sid):
        if not self.cfg.get("memory_enabled", True):
            return
        if sid in self._summarizing:
            return
        msgs = self.loaded.get(sid, [])
        every = int(self.cfg.get("memory_every", 12) or 12)
        mark = self.marks.get(sid)
        if mark is None:
            mark = max(0, len(msgs) - 1)
            self.marks[sid] = mark
        if len(msgs) - mark < every:
            return
        self._summarizing.add(sid)
        old = self._get_memory(sid)
        snapshot = list(msgs)
        names = self._role_names(sid)
        upto = len(snapshot)

        def work():
            try:
                text = memory.summarize(self.cfg.get("base_url"), self.api_key,
                                        self.cfg.get("model"), old, snapshot, names)
            except Exception as e:
                self.q.put(("mem", sid, "", upto, str(e)))
                return
            self.q.put(("mem", sid, text, upto, ""))

        threading.Thread(target=work, daemon=True).start()

    def _handle_memory(self, ev):
        _, sid, text, upto, err = ev
        self._summarizing.discard(sid)
        self.marks[sid] = upto
        if err or not text:
            return
        self.memory_cache[sid] = text
        try:
            memory.save(sid, text)
        except Exception:
            return
        if sid == self.current:
            self.lbl_input_tip.configure(text="长期记忆已更新")

    def _open_memory(self):
        sid = self.current
        if not sid:
            messagebox.showinfo("提示", "请先选择一个会话。", parent=self.root)
            return
        s = self._session(sid)
        MemoryWindow(self.root, s.get("name", ""), self._get_memory(sid),
                     on_save=lambda t: self._save_memory(sid, t),
                     on_regen=lambda cb: self._regen_memory(sid, cb))

    def _regen_memory(self, sid, callback):
        s = self._session(sid)
        msgs = list(self.loaded.get(sid, []))
        old = self._get_memory(sid)
        names = self._role_names(sid)

        def work():
            try:
                text = memory.summarize(self.cfg.get("base_url"), self.api_key,
                                        self.cfg.get("model"), old, msgs, names)
                err = ""
            except Exception as e:
                text, err = "", str(e)
            ui_call(self.root, lambda: callback(text, err))

        threading.Thread(target=work, daemon=True).start()

    def _next_reply(self, sid):
        st = self.rounds.get(sid)
        if not st:
            return
        if not st["pending"]:
            self.rounds.pop(sid, None)
            if sid == self.current:
                self.chat_view.clear_thinking()
            self._sync_input()
            return
        ch = st["pending"].pop(0)
        st["chan"] = ch["name"]
        msgs = self._build_ctx(sid, ch)
        if sid == self.current:
            self.chat_view.set_thinking(ch["name"])
        threading.Thread(target=self._worker,
                         args=(sid, st["token"], ch["id"], ch["name"], msgs),
                         daemon=True).start()

    def _worker(self, sid, token, cid, cname, msgs):
        try:
            reply = llm.chat_completion(
                self.cfg.get("base_url"), self.api_key, self.cfg.get("model"),
                msgs, self.cfg.get("temperature", 0.8),
                self.cfg.get("max_tokens", 800))
        except Exception as e:
            self.q.put(("err", sid, token, cid, cname, str(e)))
            return
        self.q.put(("ok", sid, token, cid, cname, reply))

    def _poll(self):
        """消息泵。

        这里必须保证「不管里面发生什么，最后都还会再排一次 after」。
        以前没有兜底：_handle/render 抛一次异常，下面那行 after 就再也执行不到，
        泵永久停摆，窗口还活着、还能打字，但发出去没任何反应——最难查的那种假死。
        """
        bad = False
        try:
            try:
                while True:
                    ev = self.q.get_nowait()
                    if ev and ev[0] == "mem":
                        self._handle_memory(ev)
                    elif ev and ev[0] == "note":
                        self.lbl_input_tip.configure(text=ev[1])
                    else:
                        self._handle(ev)
            except queue.Empty:
                pass
            except Exception as e:
                bad = True
                updater.log("poll 处理回复时出错：%r" % (e,))
                self._poll_errors = getattr(self, "_poll_errors", 0) + 1
                if self._poll_errors <= 3:
                    try:
                        self.lbl_input_tip.configure(text="出错了：%s" % e)
                    except Exception:
                        pass
            try:
                while True:
                    kind, payload = self.ui_q.get_nowait()
                    if kind == "show":
                        self._show_window()
                    elif kind == "quick":
                        self._show_window(quick=True)
                    elif kind == "quit":
                        self._quit_app()
                    elif kind == "update":
                        self._on_update_result(*payload)
                    elif kind == "progress":
                        self.upd_label.configure(text="正在下载新版本… " + payload)
                    elif kind == "downloaded":
                        self._apply_downloaded(payload)
                    elif kind == "update_error":
                        self._updating = False
                        self.upd_label.configure(text="更新失败：" + payload)
            except queue.Empty:
                pass
            except Exception as e:
                bad = True
                updater.log("poll 处理界面事件时出错：%r" % (e,))
        finally:
            if not bad:
                # 只要这一轮没出错就把计数清掉，否则攒满 3 次以后提示行再也不报了
                self._poll_errors = 0
            try:
                self.root.after(60, self._poll)
            except Exception:
                pass

    def _handle(self, ev):
        kind, sid, token, cid, cname, payload = ev
        st = self.rounds.get(sid)
        if not st or st["token"] != token:
            return
        if kind == "err":
            self._add_msg(sid, {"role": "error", "content": "回复失败：" + payload,
                                "speaker_id": "", "speaker_name": "", "ts": 0})
            self.rounds.pop(sid, None)
            if sid == self.current:
                self.chat_view.clear_thinking()
            self._sync_input()
            return
        ch = self._char(cid)
        msg = storage.make_message("character", payload, cid,
                                   cname or (ch or {}).get("name", "角色"))
        self._add_msg(sid, msg)
        self._maybe_summarize(sid)
        self._next_reply(sid)

    def _add_msg(self, sid, msg):
        msgs = self.loaded.setdefault(sid, [])
        msgs.append(msg)
        try:
            storage.save_messages(sid, msgs)
        except Exception:
            pass
        if sid == self.current:
            self.chat_view.append_message(msg)

    # ================= 托盘 =================
    def _icon_path(self):
        base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        p = os.path.join(base, "assets", "icon.ico")
        return p if os.path.isfile(p) else ""

    def _tray_mode(self):
        return bool(self.cfg.get("close_to_tray", True)) and self.tray is not None and self.tray.ready

    def _start_tray(self):
        if sys.platform != "win32":
            return
        try:
            from .tray import Tray
            self.tray = Tray(self._icon_path(),
                             on_show=lambda: self.ui_q.put(("show", 0)),
                             on_quick=lambda: self.ui_q.put(("quick", 0)),
                             on_quit=lambda: self.ui_q.put(("quit", 0)))
            self.tray.start()
        except Exception:
            self.tray = None

    def _hide_to_tray(self):
        try:
            self.cfg["last_session"] = self.current or ""
            storage.save_config(self.cfg)
        except Exception:
            pass
        self.root.withdraw()
        if self.tray:
            self.tray.notify("戏语还在运行", "窗口已收到托盘，右键图标可以打开或退出。")

    def _show_window(self, quick=False):
        try:
            self.root.deiconify()
            self.root.lift()
            self.root.attributes("-topmost", True)
            self.root.after(200, lambda: self.root.attributes("-topmost", False))
            self.root.focus_force()
        except Exception:
            pass
        if quick:
            self._quick_chat()
        else:
            try:
                self.txt_input.focus_set()
            except Exception:
                pass

    def _quick_chat(self):
        """托盘菜单里的「快捷聊天」：一个小输入框，直接把话发到当前会话。"""
        try:
            if self._quick_win and self._quick_win.winfo_exists():
                self._quick_win.deiconify()
                self._quick_entry.focus_set()
                return
        except Exception:
            pass
        win = tk.Toplevel(self.root)
        self._quick_win = win
        win.title("快捷聊天")
        win.configure(bg=C_CARD)
        win.transient(self.root)
        win.resizable(False, False)
        win.attributes("-topmost", True)
        w, h = 460, 150
        sw, sh = win.winfo_screenwidth(), win.winfo_screenheight()
        win.geometry("%dx%d+%d+%d" % (w, h, sw - w - 40, sh - h - 80))
        tk.Label(win, text="说一句，直接发到当前会话", bg=C_CARD, fg=C_TEXT_SUB,
                 font=font(9), anchor="w").pack(fill="x", padx=16, pady=(12, 4))
        self._quick_entry = tk.Entry(win, font=font(11), relief="flat", bg="#F5F6FA",
                                     fg=C_TEXT, insertbackground=C_TEXT,
                                     highlightthickness=1, highlightbackground=C_LINE,
                                     highlightcolor=C_ACCENT)
        self._quick_entry.pack(fill="x", padx=16, ipady=6)
        self._quick_entry.bind("<Return>", lambda e: self._quick_send())
        row = tk.Frame(win, bg=C_CARD)
        row.pack(fill="x", padx=16, pady=10)
        self._quick_entry.focus_set()
        RoundButton(row, "发送", self._quick_send, bg=C_ACCENT, height=30, padx=16,
                    parent_bg=C_CARD).pack(side="right")
        RoundButton(row, "关闭", lambda: win.destroy(), bg=C_CARD, fg=C_TEXT_SUB,
                    hover=C_ACCENT_SOFT, outline=C_LINE, height=30, padx=14,
                    parent_bg=C_CARD).pack(side="right", padx=8)

    def _quick_send(self):
        text = self._quick_entry.get().strip()
        if not text:
            return
        self._quick_entry.delete(0, "end")
        self._show_window()
        # 以前这里调的是 self._set_input(text)，但这个方法根本不存在，
        # AttributeError 被 try/except 吞掉之后输入框仍是空的，_send 直接返回，
        # 于是「快捷聊天」其实一条都发不出去。这里直接写 Text 控件。
        try:
            self.txt_input.delete("1.0", "end")
            self.txt_input.insert("1.0", text)
            self._placeholder_on = False
            self.txt_input.configure(fg=C_TEXT)
        except Exception as e:
            updater.log("快捷聊天写入输入框失败：%r" % (e,))
        self._send()
        try:
            self._quick_win.destroy()
        except Exception:
            pass

    def _quit_app(self):
        self._really_close = True
        self._on_close()

    # ================= 更新 =================
    def _auto_check_update(self):
        if not self.cfg.get("auto_update", True):
            return
        if self.cfg.get("update_policy", "all") == "off":
            return
        fails = updater.pending_apply_retry(paths.VERSION)
        if fails >= 3:
            # 同一版本连换三次都没成，别再来第四轮了，直接让人手动下载
            self.upd_label.configure(
                text="自动更新连续失败 %d 次（日志在数据目录的 app.log），点这里手动下载" % fails)
            try:
                self.upd_bar.pack(fill="x", after=self.banner)
            except Exception:
                self.upd_bar.pack(fill="x")
            return
        if fails:
            self.upd_label.configure(text="上次自动更新没换成（第 %d 次），点这里重试一次" % fails)
            try:
                self.upd_bar.pack(fill="x", after=self.banner)
            except Exception:
                self.upd_bar.pack(fill="x")
            return
        silent = START_HIDDEN and bool(self.cfg.get("silent_update", True))
        self._check_update_async(silent=silent, manual=False)

    def _check_update_async(self, silent=False, manual=False):
        def work():
            try:
                info = updater.latest_release()
                ok = updater.should_update(info, paths.VERSION,
                                           self.cfg.get("update_policy", "all"))
                self.ui_q.put(("update", (True, info, ok, silent, manual)))
            except Exception as e:
                self.ui_q.put(("update", (False, str(e), False, silent, manual)))
        threading.Thread(target=work, daemon=True).start()

    def _on_update_result(self, ok, info, need, silent, manual):
        if not ok:
            if manual:
                messagebox.showwarning("检查更新", "暂时连不上更新服务器：\n%s" % info, parent=self.root)
            return
        self.update_info = info
        if not need:
            if manual:
                messagebox.showinfo("检查更新", "已经是最新版本（%s）。" % paths.VERSION, parent=self.root)
            return

        trusted = bool(info.get("trusted"))
        if not trusted:
            # 元数据是经第三方镜像拿到的，版本号和哈希都可能被改过，不能作为自动安装的依据
            self.upd_label.configure(
                text="发现新版本 %s　（来源未经校验，请点这里到发布页手动下载）" % info["version"])
        else:
            self.upd_label.configure(
                text="发现新版本 %s（当前 %s）　点这里更新" % (info["version"], paths.VERSION))
        try:
            self.upd_bar.pack(fill="x", after=self.banner)
        except Exception:
            self.upd_bar.pack(fill="x")

        if not trusted:
            if not manual and self.tray and self.cfg.get("notify_update", True):
                self.tray.notify("戏语有新版本",
                                 "%s 可以更新了。这次没能验证来源，请到发布页手动下载。" % info["version"])
            return

        auto_dl = bool(self.cfg.get("auto_download", False))
        if auto_dl and self.cfg.get("update_policy", "all") != "off":
            self._update_now(quiet=True)
        elif not manual and self.tray and self.cfg.get("notify_update", True):
            self.tray.notify("戏语有新版本", "%s 可以更新了，点主界面上的提示条。" % info["version"])

    def _update_now(self, quiet=False):
        if self._updating:
            return
        if not self.update_info:
            # 没有版本信息（比如连续失败后点了"手动下载"那条提示）→ 直接打开发布页
            updater.open_release_page()
            return
        info = self.update_info
        if not info.get("trusted"):
            # 未经校验的版本只能手动装，自动流程一律不碰
            updater.log("跳过自动更新：元数据来源不可信")
            if not quiet:
                messagebox.showwarning(
                    "更新", "这次没能验证更新包的来源（可能是镜像线路返回的），\n"
                            "为了安全不自动替换。点确定打开下载页，手动下载即可。",
                    parent=self.root)
            updater.open_release_page()
            return
        asset = updater.pick_asset(info, "update")
        if not asset:
            if not quiet:
                messagebox.showwarning("更新", "这个版本没有找到当前系统的安装包，先打开发布页手动下载。",
                                       parent=self.root)
            updater.open_release_page()
            return
        if not asset.get("digest"):
            updater.log("跳过自动更新：%s 没有 digest" % asset.get("name"))
            if not quiet:
                messagebox.showwarning(
                    "更新", "这个版本没有提供校验值，为了安全不自动安装。\n点确定打开下载页手动下载。",
                    parent=self.root)
            updater.open_release_page()
            return
        target = updater.install_dir()
        if not updater.writable(target):
            if not quiet:
                messagebox.showwarning(
                    "更新", "程序目录没有写入权限，没法自动替换。\n"
                          "点确定打开发布页，下载安装包覆盖安装即可（角色和聊天记录不受影响）。",
                    parent=self.root)
            updater.open_release_page()
            return
        self._updating = True
        self.update_asset = asset
        self.upd_label.configure(text="正在下载 %s …" % asset["name"])
        if not quiet:
            self._show_window()

        def work():
            try:
                def prog(done, total):
                    if total:
                        pct = int(done * 100 / total)
                        self.ui_q.put(("progress", "%d%%" % pct))
                    else:
                        self.ui_q.put(("progress", "%.1f MB" % (done / 1048576.0)))
                path = updater.download(asset, progress=prog)
                self.ui_q.put(("downloaded", path))
            except Exception as e:
                self.ui_q.put(("update_error", str(e)))
        threading.Thread(target=work, daemon=True).start()

    def _apply_downloaded(self, path):
        self.upd_label.configure(text="下载完成，正在重启安装…")
        hidden = START_HIDDEN and bool(self.cfg.get("silent_update", True))
        digest = (getattr(self, "update_asset", None) or {}).get("digest", "")
        want = (self.update_info or {}).get("version", "")
        updater.note_apply(paths.VERSION)
        try:
            updater.apply_update(path, target=updater.install_dir(),
                                 launch_args=("--tray" if hidden else ""),
                                 digest=digest, version=want)
        except Exception as e:
            self._updating = False
            updater.log("替换失败：%s" % e)
            messagebox.showerror("更新", "替换文件失败：%s" % e, parent=self.root)
            return
        self.root.after(400, self._quit_app)

    # ================= 关闭 =================
    def _on_close(self):
        if self._tray_mode() and not getattr(self, "_really_close", False):
            self._hide_to_tray()
            return
        try:
            self.cfg["last_session"] = self.current or ""
            storage.save_config(self.cfg)
        except Exception:
            pass
        if self.tray:
            try:
                self.tray.stop()
            except Exception:
                pass
        self.root.destroy()


def _dpi_aware():
    if not hasattr(ctypes, "windll"):
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def _setup_style(root):
    st = ttk.Style(root)
    try:
        st.theme_use("clam")
    except Exception:
        pass
    st.configure("TNotebook", background=C_CARD, borderwidth=0, tabmargins=[0, 0, 0, 0])
    st.configure("TNotebook.Tab", padding=(14, 8), font=font(10),
                 background="#EDEFF4", foreground=C_TEXT_SUB, borderwidth=0)
    st.map("TNotebook.Tab", background=[("selected", C_CARD)],
           foreground=[("selected", C_ACCENT)])
    st.configure("Vertical.TScrollbar", background="#DCE0E9", troughcolor="#F4F5F9",
                 bordercolor="#F4F5F9", arrowcolor="#8B93A3", relief="flat", arrowsize=12)
    st.map("Vertical.TScrollbar", background=[("active", "#C9CFDB")])


def main(start_hidden=False):
    global START_HIDDEN
    START_HIDDEN = bool(start_hidden)
    _dpi_aware()
    paths.ensure_dirs()
    # 出问题的时候总得有个地方看：以后凡是没被 catch 的异常都落到 app.log
    def _hook(exc_type, exc, tb):
        try:
            import traceback
            updater.log("未捕获异常：\n" + "".join(traceback.format_exception(exc_type, exc, tb)))
        except Exception:
            pass
        try:
            sys.__excepthook__(exc_type, exc, tb)
        except Exception:
            pass
    sys.excepthook = _hook
    updater.log("启动 v%s（%s, frozen=%s）" % (paths.VERSION, sys.platform,
                                          getattr(sys, "frozen", False)))
    try:
        updater.cleanup_old_versions()
    except Exception:
        pass
    root = tk.Tk()
    root.withdraw()
    try:
        dpi = root.winfo_fpixels("1i") or 96.0
    except Exception:
        dpi = 96.0
    scale = max(1.0, dpi / 96.0)
    try:
        root.tk.call("tk", "scaling", dpi / 72.0)
    except Exception:
        pass
    root.title("戏语 · AI 角色扮演聊天")
    _setup_style(root)
    sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
    w = int(min(1180 * scale, sw * 0.92))
    h = int(min(770 * scale, sh * 0.88))
    root.geometry("%dx%d+%d+%d" % (w, h, (sw - w) // 2, max(0, (sh - h) // 2 - 20)))
    root.minsize(int(900 * scale), int(600 * scale))
    if not START_HIDDEN:
        root.deiconify()
    App(root, scale)
    root.mainloop()


if __name__ == "__main__":
    main()
