"""Extensible Windows workbench. Blocking operations never run on the Tk thread."""
import json
from pathlib import Path
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from persona_runtime.foundation.config import ConfigStore, atomic_json
from persona_runtime.operations.deployment import prepare
from persona_runtime.channels.desktop.desktop_client import LocalClient
from persona_runtime.channels.desktop.workbench_instance import acquire_or_wake, wait_for_previous_components
from persona_runtime.operations.lifecycle import ServiceController
from persona_runtime.foundation.models import identifier
from persona_runtime.reused.logs import LogTail
from persona_runtime.reused.tasks import TaskHub
from persona_runtime.channels.desktop.desktop_organization import OrganizationUI
from persona_runtime.channels.desktop.desktop_profile import ProfileUI
from persona_runtime.channels.desktop.desktop_character import CharacterUI
from persona_runtime.channels.desktop.desktop_batches import BatchUI
from persona_runtime.channels.desktop.desktop_delivery import DeliveryUI
from persona_runtime.channels.desktop.desktop_quotas import QuotaUI
from persona_runtime.channels.desktop.desktop_archive import ArchiveUI
from persona_runtime.channels.desktop.desktop_archive_search import ArchiveSearchUI
from persona_runtime.channels.desktop.desktop_context import ContextUI
from persona_runtime.channels.desktop.desktop_sessions import SessionUI
from persona_runtime.channels.desktop.desktop_selector import SelectorUI
from persona_runtime.channels.desktop.desktop_runtime import RuntimeUI,connection_status_text
from persona_runtime.channels.desktop.desktop_links import open_browser
from persona_runtime.channels.desktop.desktop_knowledge import KnowledgeUI
from persona_runtime.channels.desktop.desktop_memory import MemoryUI
from persona_runtime.channels.desktop.desktop_shutdown import ShutdownUI
from persona_runtime.channels.desktop.desktop_widgets import (
    ScrollNavigation, ScrollPage, cancelled_companion_generation, compact_usage,
)

from .desktop_labels import APP_EXIT_TIMEOUT, DISPLAY_ERRORS, ERRORS, LABELS, PHASES
from .desktop_layout import LayoutUI
from .desktop_chat import ChatUI
from .desktop_dialogs import DialogUI


__all__ = [
    "Workbench", "run", "compact_usage", "cancelled_companion_generation",
    "ScrollNavigation", "ScrollPage", "PHASES", "DISPLAY_ERRORS", "LABELS", "ERRORS",
]


class Workbench(LayoutUI, ChatUI, DialogUI, MemoryUI, ShutdownUI, KnowledgeUI, RuntimeUI, SelectorUI, SessionUI, ContextUI, ArchiveSearchUI, ArchiveUI, QuotaUI, DeliveryUI, BatchUI, CharacterUI, ProfileUI, OrganizationUI, tk.Tk):
    # Extension points: add a page builder or a ServiceAdapter without replacing the shell.
    PAGE_REGISTRY = (("home", "首页", "build_home"), ("chat", "聊天", "build_chat"),
                     ("persona", "人格与记忆", "build_persona"), ("connection", "QQ 连接", "build_connection"),
                     ("model", "模型", "build_model"), ("organization", "记忆整理", "build_organization"),
                     ('profile','人格与关系','build_profile'),
                     ('runtime','运行与约定提醒','build_runtime'),
                     ('knowledge','世界知识','build_knowledge'),
                     ('character','角色资料','build_character'),
                     ('batches','输入与缓冲','build_batches'),
                     ('delivery','回复投递','build_delivery'),
                     ('archive','原始档案','build_archive'),
                     ('archive-search','档案检索','build_archive_search'),
                     ('context','认知上下文','build_context_page'),
                     ('sessions','会话与主题','build_sessions_page'),
                     ("diagnostics", "故障排查", "build_diagnostics"))

    def __init__(self, paths, *, managed_lifecycle=False, controller=None):
        super().__init__()
        self.paths = paths
        self.config = ConfigStore(paths)
        self.config.initialize()
        self.client = LocalClient(self.config)
        self.hub = TaskHub()
        self.controller = controller or ServiceController(paths, self.hub.progress)
        self.controller.notify = self.hub.progress
        self.managed_lifecycle = managed_lifecycle
        self.shutdown_started = False
        self.closed = False
        self.tray_hidden = False
        self.tray = None
        self.buttons = []
        self.personas = []
        self.persona_rows = None
        self.persona_read_sequence = 0
        self.show_deleted_personas = tk.BooleanVar(value=False)
        self.session_id = None
        self.persona_id = None
        self.chat_version = None
        self.pending_notice_view = None
        self.notice_confirmed = set()
        self.turns = []
        self.selected_request = None
        self.view_epoch = 0
        self.memory_rows = []
        self.last_ready = False
        self.tail = LogTail()
        self.current_page = "home"
        self.notice = tk.StringVar(value="")
        self.status_text = tk.StringVar(value="正在读取本项目状态…")
        self.operation_text = tk.StringVar(value="没有正在执行的操作")
        self.persona_choice = tk.StringVar()
        self.memory_query = tk.StringVar()
        self.qq_vars = {key: tk.StringVar() for key in ("bot_qq", "owner_qq", "service_port", "napcat_port", "astrbot_port", "onebot_port", "qq_backend", "snowluma_port")}
        self.model_vars = {key: tk.StringVar() for key in ("base_url", "name", "api_key", "timeout", "max_tokens", "hourly_limit", "max_input_chars")}
        self.clear_key = tk.BooleanVar(value=False)
        self.allow_queue_cancel = tk.BooleanVar(value=False)
        self.qq_wait_notice = tk.BooleanVar(value=False)
        self.qq_wait_seconds = tk.StringVar(value="15")
        self.log_source = tk.StringVar(value="service")
        self.log_search = tk.StringVar()
        self.init_organization_vars()
        self.init_knowledge_vars()
        self.init_runtime_vars()
        self.init_profile_vars()
        self.init_character_vars()
        self.init_batch_vars()
        self.init_delivery_vars()
        self.init_archive_vars()
        self.init_archive_search_vars()
        self.init_context_vars()
        self.init_session_vars()
        from persona_runtime import __version__
        self.title("Persona-Centric Agent Runtime (PCAR) · "+__version__)
        self.geometry(f"{min(1120, self.winfo_screenwidth()-50)}x{min(780, self.winfo_screenheight()-100)}")
        self.minsize(780, 560)
        self.build_shell()
        from persona_runtime.dialogue.research.en5_display import DesktopDisplayCapture
        self.en5_display=DesktopDisplayCapture.attach(self)
        from persona_runtime.channels.desktop.scene_desktop import SceneBubbles
        self.scene_bubbles=SceneBubbles(self)
        self.load_config_fields()
        self.protocol("WM_DELETE_WINDOW", self.close_window)
        self.after(100, self.tick)
        self.after(300, self.poll)
        self.after(450, self.refresh_conversation)
        self.after(900, self.poll_organization)
        self.after(1100,self.poll_profile)
        self.after(1200,self.poll_batches)
        self.after(1500,self.poll_deliveries)
        if self.managed_lifecycle:
            from persona_runtime.operations.app_runtime import AppRuntime
            self.runtime = AppRuntime(self.controller)
            self.runtime.start()
            from persona_runtime.persistence.migration import migration_pending
            if migration_pending(self.paths):self.notice.set('迁移资料已载入；请先在本机配置模型并确认使用范围，再开始对话。')
            try:
                from persona_runtime.channels.desktop.tray import Tray
                self.tray=Tray(self)
            except Exception:
                self.notice.set('托盘暂不可用，窗口保持可见。')
            self.after(500,self.check_wakeup)

    def run_task(self, name, resources, action, success=None, quiet=False, urgent=False, failure=None, error_current=None):
        if getattr(self,'_repair_window',None) is not None and not urgent:
            if not quiet:self.notice.set('工作台正在核对本机状态，完成后可继续操作。')
            return None
        if quiet and getattr(self,'tray_hidden',False):return None
        if self.closed and self.managed_lifecycle:
            return None
        if not urgent and any("emergency" in operation.resources for operation in self.hub.active.values()):
            if not quiet:
                self.notice.set("强制停止正在执行，请等待完成。")
            return None
        def report_failure(error):
            # Background refreshes must not overwrite a foreground result.
            # Reads can also expire with their view/target; writes and service
            # operations keep their normal diagnostics and editor callbacks.
            if not quiet and (error_current is None or error_current()):
                self.notice.set(ERRORS.get(str(error), str(error)))
            if failure:
                failure(error)
        operation = self.hub.start(name, resources, lambda cancel: action(cancel), success=success, failure=report_failure, quiet=quiet, urgent=urgent)
        if not operation and not quiet:
            self.notice.set("相关操作仍在进行，请等待完成。")
        return operation

    def load_config_fields(self):
        value = self.config.public()
        for key, var in self.qq_vars.items():
            var.set(str(value[key]))
        for key, var in self.model_vars.items():
            if key != "api_key":
                var.set(str(value["model"][key]))
        self.key_status.set("已保存密钥（Windows 加密保护）" if value["model"]["has_key"] else "尚未保存密钥")
        settings = value["interaction"]
        self.allow_queue_cancel.set(settings["cancel_queued"])
        self.qq_wait_notice.set(settings["qq_wait_notice"])
        self.qq_wait_seconds.set(str(settings["qq_wait_seconds"]))
        self.load_organization_fields(value)

    def save_interaction(self):
        try:
            seconds = int(self.qq_wait_seconds.get())
        except ValueError:
            self.notice.set("等待阈值须为 5–120 的整数秒。")
            return
        value = {"cancel_queued": self.allow_queue_cancel.get(), "qq_wait_notice": self.qq_wait_notice.get(), "qq_wait_seconds": seconds}
        self.run_task("保存私聊设置", {"config"}, lambda _: self.config.update({"interaction": value}),
                      lambda _: self.notice.set("私聊设置已保存；未调用模型。"))

    def start_one(self, role):
        self.run_task("启动" + LABELS[role], {"lifecycle", "config"}, lambda _: self.controller.start(role))

    def prepare_components(self):
        import os
        source=None;root=self.paths.home/'components/napcat'
        if self.config.load()['qq_backend'] == 'napcat' and not os.environ.get('PCAR_NAPCAT_SOURCE') and not all((root/name).is_dir() for name in ('native','node_modules','static','worker')):
            source=filedialog.askdirectory(parent=self,title='选择已解压的 NapCat 组件目录')
            if not source:return
        self.run_task("准备独立组件", {"lifecycle", "config"}, lambda _: self.prepare_stopped(source),
                      lambda _: self.notice.set("独立组件已准备。填写连接配置后可启动。"))

    def prepare_stopped(self,source=None):
        if any(self.controller.owned(role) for role in LABELS):
            raise ValueError("准备组件前请先停止本项目全部服务。")
        return prepare(self.paths,source=source)

    def stop_everything(self):
        prompt = ('停止PCAR服务和SnowLuma连接？外部QQ登录由独立SnowLuma管理。'
                  if self.config.load()['qq_backend'] == 'snowluma' else '正常停止本项目全部服务，包括 QQ 登录进程？')
        if messagebox.askyesno("停止本项目 QQ", prompt):
            self.run_task("全部停止", {"lifecycle", "config"}, lambda _: self.controller.stop_all(True))

    def force_stop_everything(self):
        if not messagebox.askyesno("强制停止全部相关程序", "将结束当前实例所属组件及其子进程。\n\n不等待请求完成；未保存的工作可能丢失。当前工作台保留。确定执行？"):
            return
        for operation in self.hub.active.values():
            operation.cancel.set()
        def done(report):
            self.session_id = None
            self.last_ready = False
            if report["success"]:
                self.status_text.set("相关程序已强制停止。")
                self.notice.set("当前实例组件已停止。记录：" + report["report_file"])
            else:
                remaining = ", ".join(f"{p['name']} (PID {p['pid']})" for p in report["remaining"])
                self.notice.set("仍有程序未结束：" + remaining + "。查看停止报告；可能需要管理员权限。")
        self.run_task("强制停止全部相关程序", {"emergency"}, lambda _: self.controller.force_stop_all(), done, urgent=True)

    def force_stop_qq(self):
        if not messagebox.askyesno("强制停止 QQ", "将以管理员权限强制结束全部 QQ（包括普通 QQ）、NapCat 和 QQ 启动进程，包含外部进程。\n\n人格服务与消息服务保持运行；聊天草稿保留。出现 Windows 管理员授权时请确认。完成后需重新启动 QQ 并登录。确定执行？"):
            return
        def done(report):
            if report["success"]:
                self.notice.set("QQ 已强制停止；人格服务与消息服务保持运行。请在故障排查页启动 QQ 连接并重新登录。记录：" + report["report_file"])
            else:
                remaining = ", ".join(f"{p['name']} (PID {p['pid']})" for p in report["remaining"])
                self.notice.set("QQ 强停后仍有进程：" + remaining + "。请查看报告：" + report["report_file"])
            self.after(500, lambda: self.poll(force=True))
        self.run_task("强制停止 QQ", {"emergency"}, lambda _: self.controller.force_stop_qq(), done, urgent=True)

    def save_connection(self):
        values = {k: v.get().strip() for k, v in self.qq_vars.items()}
        try:
            for key in ("service_port", "napcat_port", "astrbot_port", "onebot_port", "snowluma_port"):
                values[key] = int(values[key])
        except ValueError:
            self.notice.set("端口须填写整数。")
            return
        def action(_):
            if any(self.controller.owned(role) for role in LABELS):
                raise ValueError("请先停止本项目全部服务，包括 QQ，再修改连接。")
            return self.config.update(values)
        self.run_task("保存连接", {"config", "lifecycle"}, action, lambda _: self.notice.set("连接设置已保存。"))

    def show_snowluma_settings(self):
        from persona_runtime.operations.deployment import snowluma_settings
        self.run_task('读取SL连接参数', {'config', 'lifecycle'}, lambda _: snowluma_settings(self.paths),
                      lambda value: self.show_json('SnowLuma反向WebSocket连接参数', value))

    def save_model(self):
        values = {k: v.get().strip() for k, v in self.model_vars.items()}
        try:
            for key in ("timeout", "max_tokens", "hourly_limit", "max_input_chars"):
                values[key] = int(values[key])
        except ValueError:
            self.notice.set("调用限制须填写整数。")
            return
        if not values["api_key"] and not self.clear_key.get():
            values.pop("api_key")
        def done(_):
            self.model_vars["api_key"].set("")
            self.clear_key.set(False)
            self.load_config_fields()
            self.notice.set("模型配置已保存，未调用模型。")
        self.run_task("保存模型", {"config"}, lambda _: self.config.update({"model": values}), done)

    def test_model(self):
        if messagebox.askyesno("真实模型测试", "使用已保存配置请求模型一次，可能计费，并计入每小时限额。继续？"):
            self.run_task("测试模型", {"model-test"}, lambda _: self.client.call("POST", "/v1/model-test", {}), self.watch_test)

    def watch_test(self, turn):
        if turn["status"] in ("queued", "running"):
            self.after(700, lambda: self.run_task("等待模型测试", {"model-test"}, lambda _: self.client.call("GET", "/v1/requests/"+turn["id"]), self.watch_test))
        else:
            self.notice.set("模型测试成功，用量：" + json.dumps(turn["usage"], ensure_ascii=False) if turn["status"] == "completed" else ERRORS.get(turn["error_code"], turn["error_code"]))

    def refresh_personas(self):
        epoch = self.view_epoch
        self.persona_read_sequence += 1
        sequence=self.persona_read_sequence
        include_deleted=self.show_deleted_personas.get()
        previous=self.selected_persona()
        def done(rows):
            if self.closed or epoch != self.view_epoch or sequence!=self.persona_read_sequence or include_deleted!=self.show_deleted_personas.get():
                return
            self.persona_rows=rows
            self.personas = [r for r in rows if not r.get('deleted')]
            self.persona_list.delete(0, "end")
            for row in rows:
                self.persona_list.insert("end", ("● " if row["selected"] else "○ ") + row["name"] + " · " + row["id"][:8]+(' · 副本' if row.get('copy_of') else '')+(' · 已删除' if row.get('deleted') else '')+(' · 个人私有／禁止原体验收' if row.get('private_protected') else ''))
            if previous:
                match=next((i for i,r in enumerate(rows) if r['id']==previous['id']),None)
                if match is not None:self.persona_list.selection_set(match)
            self.chat_persona["values"] = [p["name"] + " · " + p["id"][:8] for p in self.personas]
            selected = next((p for p in rows if p["selected"]), None)
            # Archive reads need the active identity even before any chat
            # session has been selected. Reading the list creates no session.
            if self.persona_id is None and selected:
                self.persona_id = selected["id"]
            self.persona_choice.set(selected["name"] + " · " + selected["id"][:8] if selected else "")
        self.run_task("读取人格", {"persona-read"}, lambda _: self.client.manage("persona.list",**({'include_deleted':True} if include_deleted else {})), done, quiet=True)

    def manage_selected_persona(self,action):
        row=self.selected_persona()
        if not row:return
        epoch=self.view_epoch;target=row['id']
        def current():
            selected=self.selected_persona()
            return not self.closed and epoch==self.view_epoch and selected and selected['id']==target
        def ready(value):
            if not current():return
            if action=='trash' and value['private_original']:
                self.notice.set('正式私有人格受到保护，不能删除；请使用独立副本。');return
            if action=='trash' and value['selected']:
                self.notice.set('请先切换到另一个人格，再删除当前人格。');return
            if action=='clone' and value['deleted']:
                self.notice.set('请先恢复回收站人格，再建立副本。');return
            if action=='restore' and not value['deleted']:
                self.notice.set('该人格未被删除，无需恢复。');return
            descriptions={'clone':'建立独立ID，复制核心、表达和角色资料；不继承聊天、记忆或临时状态。双入口默认开启自然缓冲、自然分条、工作集和角色语义增强，不复制旧入口政策。私有副本保留原始初始关系及隐私保护，测试仍需独立运行目录。',
                'trash':'移入回收站并隐藏，历史记录保留，可恢复。未决任务会阻止删除。',
                'restore':'从回收站恢复原身份及历史，不自动切换当前人格或运行任务。'}
            if not messagebox.askyesno('确认人格操作',value['name']+' · '+target[:8]+'\n\n'+descriptions[action],default='no'):return
            args={'persona_id':target,'operation_id':identifier(),'expected_selected':value['current_persona_id']}
            if action=='clone':args['expected_versions']=value['versions']
            else:args['expected_revision']=value['revision']
            def saved(_):
                self.notice.set({'clone':'副本已建立，当前人格保持不变。','trash':'人格已移入回收站，历史记录保留。','restore':'人格已恢复。'}[action])
                self.refresh_personas()
            self.run_task('保存人格操作',{'persona'},lambda _:self.client.manage('persona.'+action,**args),saved)
        self.run_task('核对选中人格',{'persona-read'},lambda _:self.client.manage('persona.inspect',persona_id=target),ready,error_current=current)

    def create_template(self):
        self.run_task("创建模板", {"persona"}, lambda _: self.client.manage("persona.create"), lambda _: self.refresh_personas())

    def check_private_compatibility(self):
        row=self.selected_persona()
        if not row:return
        def read(_):
            from persona_runtime.private_personas import PrivatePersonas
            from persona_runtime.persistence.storage import Store
            private=PrivatePersonas(self.paths)
            record=private.record_for_persona(row['id'])
            return private.check(Store(self.paths),record['id'],persona_id=row['id']) if record else {'private':False,'message':'本机未登记为受保护的个人角色。'}
        self.run_task('私有角色只读检查',{'persona-read'},read,lambda value:self.show_json('私有兼容检查（零模型调用）',value))

    def import_persona(self):
        path = filedialog.askopenfilename(initialdir=self.paths.home / "config", filetypes=[("人格 JSON", "*.json")])
        if path:
            package=json.loads(Path(path).read_text(encoding='utf-8-sig'))
            if package.get('format_version') in (17,18,19,20,21,22,23):
                if not messagebox.askyesno('导入历史','将创建新角色并保留导出中的业务历史供核对。原任务和授权不恢复，导入记忆不自动成为已确认事实，自动记忆默认关闭。继续？'):return
                operation_id=identifier();selected=self.persona_id
                self.run_task('导入业务历史',{'persona'},lambda _:self.client.manage('persona.import-export',package=package,expected_selected=selected,operation_id=operation_id),lambda _:self.refresh_personas())
            else:self.run_task("导入新的人格", {"persona"}, lambda _: self.client.manage("persona.create", spec=package), lambda _: self.refresh_personas())

    def selected_persona(self):
        selection = self.persona_list.curselection()
        rows=self.persona_rows if self.persona_rows is not None else self.personas
        return rows[selection[0]] if selection and selection[0]<len(rows) else None

    def use_selected_persona(self):
        row = self.selected_persona()
        if row:
            if row.get('deleted'):
                self.notice.set('请先恢复该人格，再切换使用。');return
            self.use_persona(row["id"])

    def select_persona(self):
        index = self.chat_persona.current()
        if index >= 0:
            self.use_persona(self.personas[index]["id"])

    def use_persona(self, persona_id):
        if not self.character_can_leave():return
        shown=self.painted_notice()
        bubble=self.scene_bubbles.receipt()
        self.companion_policies={}
        self.chat_mode_text.set('聊天方案：待读取当前人格入口政策。')
        self.update_disposition_companion_controls()
        self.invalidate_context()
        self.invalidate_search()
        self.invalidate_archive()
        self.clear_archive_reference()
        self.view_epoch += 1
        self.pending_notice_view = None
        self.delivery_rows = []
        self.delivery_tree.delete(*self.delivery_tree.get_children())
        self.show_delivery_parts()
        def done(_):
            self.session_id = None
            self.turns = []
            self.notice.set("人格已切换，正在读取会话。")
            self.refresh_personas()
            self.load_chat()
            self.search_memory()
        def switch(_):
            self.confirm_scene_bubble(bubble)
            self.confirm_painted_notice(shown)
            return self.client.manage("persona.use",persona_id=persona_id)
        self.run_task("切换人格", {"persona", "chat"}, switch, done)

    def edit_relationship(self):
        self.edit_profile_text('relationship')

    def api_action(self, action, **args):
        def done(value):
            self.notice.set("操作完成" + ("：" + value["path"] if isinstance(value, dict) and "path" in value else ""))
            if action.startswith("memory."):
                self.search_memory()
        self.run_task("执行操作", {"memory" if action.startswith("memory.") else "management"}, lambda _: self.client.manage(action, **args), done)

    def backup_config(self):
        def action(_):
            target = self.paths.home / "backups" / ("config-" + identifier() + ".json")
            atomic_json(target, self.config.load())
            return str(target)
        self.run_task("备份加密配置", {"config"}, action, lambda path: self.notice.set("加密配置已备份：" + path))

    def open_panel(self, role):
        def action(_):
            url = self.controller.management_url(role)
            try:
                opened = open_browser(url)
            except Exception:
                raise ValueError("无法启动默认浏览器，请检查 Windows 的默认浏览器设置。") from None
            if not opened:
                raise ValueError("默认浏览器未接受打开请求，请检查 Windows 的默认浏览器设置。")
        self.run_task("打开管理页面", {"panel"}, action,
                      lambda _: self.notice.set("已请求默认浏览器打开管理页。"))

    def read_logs(self):
        source, query = self.log_source.get(), self.log_search.get()
        def action(_):
            path = self.paths.home / "logs" / (source + ".jsonl")
            self.tail.states.pop(str(path), None)
            text = self.tail.read(path)
            return "\n".join(line for line in text.splitlines() if not query or query.lower() in line.lower())
        def done(text):
            self.log_text.configure(state="normal")
            self.log_text.delete("1.0", "end")
            self.log_text.insert("end", text or "暂无匹配的元数据日志。")
            self.log_text.configure(state="disabled")
        self.run_task("读取日志", {"logs"}, action, done, quiet=True)

    def poll(self, force=False):
        if self.closed:
            return
        def done(states):
            self.refresh_quotas()
            self.status_text.set("\n".join(LABELS[role] + "：" + value["state"] for role, value in states.items()))
            self.login_text.set(connection_status_text(states))
            ready = states["service"]["state"] == "运行"
            if ready and not self.last_ready:
                self.refresh_personas()
            self.last_ready = ready
            if ready:
                self.run_task("检查待投递", {"delivery-read"}, lambda _: self.client.manage("delivery.pending"),
                    lambda rows: self.delivery_note.set("QQ 待处理投递：" + str(len(rows)) + " 条（不会自动补发不确定消息）"), quiet=True)
        self.run_task("检查状态", {"poll"}, lambda _: self.controller.snapshot(), done, quiet=True)
        if not force:
            self.after(5000, self.poll)

    def cancel_tasks(self):
        for operation in self.hub.active.values():
            if operation.name == "启动服务":
                operation.cancel.set()
        self.notice.set("已请求取消后续启动步骤；当前安全操作会完成。")

    def tick(self):
        runtime=getattr(self,'runtime',None)
        if runtime and not self.shutdown_started and time.monotonic()>=getattr(self,'_repair_poll_at',0):
            self._repair_poll_at=time.monotonic()+.5
            self.render_repair(runtime.repair.status())
        if self.closed:
            return
        for operation, kind, value, callback, quiet in self.hub.drain():
            if kind == "progress":
                self.notice.set(value)
            elif callback:
                try:
                    callback(value)
                except Exception:
                    self.notice.set("界面刷新未完成，请重新读取对应页面。")
            elif kind == "error" and not quiet:
                self.notice.set(ERRORS.get(str(value), str(value)))
        active = list(self.hub.active.values())
        self.operation_text.set("；".join(op.name + " · " + op.phase for op in active if op.name != "检查状态") or "没有正在执行的操作")
        resources = set().union(*(op.resources for op in active)) if active else set()
        for button, required in self.buttons:
            if button.winfo_exists():
                state="disabled" if required & resources or "emergency" in resources or getattr(button,'companion_disabled',False) else "normal"
                if str(button.cget("state")) != state:button.configure(state=state)
        if any(op.name != "检查状态" for op in active):
            self.progress.start(15)
        else:
            self.progress.stop()
        self.after(100, self.tick)

    def render_repair(self,record):
        from persona_runtime.channels.local.local_repair import ACTIVE
        window=getattr(self,'_repair_window',None)
        if not record or record['phase'] not in ACTIVE:
            if window is not None:window.grab_release();window.destroy();self._repair_window=None
            return
        if window is None:
            window=tk.Toplevel(self);window.transient(self);window.protocol('WM_DELETE_WINDOW',lambda:None)
            self._repair_label=ttk.Label(window,padding=16,wraplength=360)
            self._repair_label.pack()
            ttk.Button(window,text='安全退出工作台',command=self.close_window).pack(padx=16,pady=10)
            self._repair_window=window;window.grab_set()
        window.title('工作台暂时只读' if record['phase']=='read_only' else '修复中')
        self._repair_label.configure(text='本机状态暂时无法核验，将自动复查。' if record['phase']=='read_only' else
                                    '正在核对修复结果。' if record['phase']=='verifying' else
                                    '正在恢复本机聊天服务。' if record['action']=='restart_service' else '正在检查数据目录能否写入。')



def run(paths):
    import os
    from persona_runtime.channels.desktop.workbench_errors import report_failure
    lock = controller = window = None
    stage = 'initialize_paths'
    failed = False
    try:
        paths.initialize()
        stage = 'instance_lock'
        lock = acquire_or_wake(paths)
        if lock is None:
            return
        stage = 'console_lease'
        controller = ServiceController(paths)
        lease = controller.start_console()
        # Pre-lease hosts and a crashed console must not obstruct the new one.
        stage = 'cleanup_legacy'
        wait_for_previous_components(controller, lease)
        stage = 'create_workbench'
        window = Workbench(paths, managed_lifecycle=True, controller=controller)
        def exit_after_close():
            # Only the standalone app owns this fallback. Widget tests and
            # embedded Workbenches never terminate their caller's process.
            import threading
            timer=threading.Timer(1,lambda:os._exit(0 if window.shutdown_started else 1))
            timer.daemon=True;timer.start()
        window._process_exit_after_close=exit_after_close
        def bound_process_exit():
            if getattr(window,'_exit_deadline_started',False):return
            window._exit_deadline_started=True
            timer=threading.Timer(APP_EXIT_TIMEOUT,lambda:os._exit(1))
            timer.daemon=True;timer.start()
        window._process_exit_watchdog=bound_process_exit
        stage = 'mainloop'
        window.mainloop()
    except Exception as exc:
        failed = True
        report_failure(paths, exc, stage)
        raise
    finally:
        try:
            if controller is not None:
                if window is not None and not window.shutdown_started:controller.shutdown()
                else:controller.end_console()
        except Exception as exc:
            failed = True
            report_failure(paths, exc, 'console_cleanup')
            raise
        finally:
            try:
                if lock is not None:
                    lock.close()
            except Exception as exc:
                failed = True
                report_failure(paths, exc, 'lock_release')
                raise
            finally:
                # No worker thread may leave a headless process after the window,
                # including an unexpected Tk mainloop failure.
                if window is not None:
                    os._exit(0 if window.shutdown_started and not failed else 1)
