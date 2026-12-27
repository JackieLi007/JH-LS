"""选择表格和本体，核对自动建议后再统计。"""

import os
import tkinter as tk
from pathlib import Path
from queue import Empty, Queue
from threading import Thread
from tkinter import filedialog, messagebox, ttk
from types import SimpleNamespace

from .audit import percent, run
from .baseline import preview

INK, BLUE, MUTED, PAPER = "#183153", "#135ba4", "#526781", "#f2f6fa"
FONT = "Microsoft YaHei UI"


def label(parent, text, color=INK, bold=False, size=10, **kw):
    return tk.Label(
        parent,
        text=text,
        bg=parent.cget("bg"),
        fg=color,
        anchor="w",
        justify="left",
        font=(FONT, size, "bold" if bold else "normal"),
        **kw,
    )


def button(parent, text, command):
    return tk.Button(
        parent,
        text=text,
        command=command,
        bg=BLUE,
        fg="white",
        activebackground="#10487c",
        activeforeground="white",
        relief="flat",
        padx=16,
        pady=6,
        cursor="hand2",
        font=(FONT, 10, "bold"),
        disabledforeground="#9bb7d0",
    )


class Window:
    def __init__(self, root):
        self.root = root
        root.title("表格抽取与入库测试")
        root.geometry(
            f"{min(1200, root.winfo_screenwidth() - 60)}x{min(830, root.winfo_screenheight() - 100)}"
        )
        root.minsize(830, 540)
        root.configure(bg=PAPER)
        root.option_add("*Font", (FONT, 10))
        self.table, self.onto, self.sheet = tk.StringVar(), tk.StringVar(), tk.StringVar()
        self.start, self.depth = tk.StringVar(value="1"), tk.StringVar(value="1")
        self.snapshot = None
        self.dest = None
        bar = tk.Frame(root, bg=INK, padx=22, pady=12)
        bar.pack(fill="x")
        label(bar, "表格入图校验", "white", True, 15).pack(side="left")
        label(bar, "预期统计   /   实际抽取   /   Neo4j 抽样核验", "#c6daef").pack(side="right")
        form = tk.Frame(root, bg="white", padx=20, pady=10)
        form.pack(fill="x", padx=16, pady=(14, 8))
        form.columnconfigure(1, weight=1)
        for i, (title, var) in enumerate([("数据表格", self.table), ("本体 JSON", self.onto)]):
            label(form, title, bold=True).grid(row=i, column=0, padx=(0, 16))
            ttk.Entry(form, textvariable=var, state="readonly").grid(
                row=i, column=1, sticky="ew", ipady=3, pady=3
            )
            ttk.Button(form, text="选择文件…", command=lambda j=i: self.pick(j)).grid(
                row=i, column=2, padx=(12, 0)
            )
        opt = tk.Frame(form, bg="white")
        opt.grid(row=2, column=0, columnspan=3, sticky="ew", pady=(8, 0))
        label(opt, "工作表").pack(side="left")
        self.sheets = ttk.Combobox(opt, textvariable=self.sheet, state="readonly", width=19)
        self.sheets.pack(side="left", padx=(8, 20))
        for txt, var in [("表头起始行", self.start), ("表头行数", self.depth)]:
            label(opt, txt).pack(side="left")
            ttk.Entry(opt, textvariable=var, width=5).pack(side="left", padx=(8, 20))
        button(opt, "匹配表头", self.match).pack(side="right")
        bottom = tk.Frame(root, bg="white", padx=18, pady=10)
        bottom.pack(side="bottom", fill="x")
        self.go = button(bottom, "确认并运行测试", self.confirm)
        self.go.pack(side="right")
        self.folder = ttk.Button(bottom, text="打开结果目录", command=lambda: os.startfile(self.dest))
        self.folder.pack(side="right", padx=12)
        self.status = label(bottom, "", MUTED, wraplength=485)
        self.status.pack(side="left")
        self.content = tk.Frame(root, bg="white")
        self.content.pack(fill="both", expand=True, padx=16, pady=(0, 10))
        for var in (self.table, self.onto, self.sheet, self.start, self.depth):
            var.trace_add("write", self.reset)
        self.reset()

    def clear(self):
        self.root.unbind("<MouseWheel>")
        for w in self.content.winfo_children():
            w.destroy()

    def reset(self, *_):
        self.snapshot = self.dest = None
        self.go.configure(state="disabled")
        self.folder.configure(state="disabled")
        self.status.configure(text="确认前只预览匹配，不生成统计结果。", fg=MUTED)
        self.clear()
        label(self.content, "选择 CSV 或 XLSX 表格和本体 JSON 后，点击“匹配表头”。", MUTED, True, 12).place(
            relx=0.5, rely=0.42, anchor="center"
        )
        label(self.content, "可调整表头位置，核对每列的样例、节点类型和关系方向。", MUTED).place(
            relx=0.5, rely=0.54, anchor="center"
        )

    def load_example(self):
        folder = Path(__file__).resolve().parent / "示例"
        self.table.set(str(folder / "系统与单机故障排查样表.csv"))
        self.onto.set(str(folder / "系统与单机故障排查本体.json"))
        self.sheets.configure(values=["CSV"])
        self.sheet.set("CSV")
        self.match()

    def pick(self, i):
        path = filedialog.askopenfilename(
            filetypes=[("本体 JSON", "*.json") if i else ("表格", "*.csv *.xlsx")]
        )
        if not path:
            return
        if i:
            self.onto.set(path)
            return
        try:
            names = ["CSV"]
            if path.lower().endswith(".xlsx"):
                from openpyxl import load_workbook

                book = load_workbook(path, read_only=True)
                names = book.sheetnames
                book.close()
            self.table.set(path)
            self.sheets.configure(values=names)
            self.sheet.set(names[0])
        except Exception as e:
            messagebox.showerror("读取表格失败", str(e))

    def match(self):
        self.reset()
        try:
            self.args = SimpleNamespace(
                table=Path(self.table.get()),
                ontology=Path(self.onto.get()),
                database=None,
                sheet=self.sheet.get(),
                header=int(self.start.get()),
                depth=int(self.depth.get()),
                seed=42,
                encoding="utf-8-sig",
                version=None,
                out=None,
            )
            self.snapshot = preview(self.args)
            self.plan = self.snapshot[-1]
            self.render()
        except Exception as e:
            self.reset()
            messagebox.showerror("无法匹配", str(e))

    def render(self, position=0):
        self.clear()
        p = self.plan
        meta = self.snapshot[0]
        box = self.content
        label(
            box,
            f"  {meta['本体名称']}   ·   版本 {meta['版本'] or '未标注'}   ·   {meta['数据行']} 行数据",
            BLUE,
            True,
            11,
        ).pack(fill="x", pady=6)
        canvas = tk.Canvas(box, bg="white", highlightthickness=0)
        scroll = ttk.Scrollbar(box, orient="vertical", command=canvas.yview)
        scroll.pack(side="right", fill="y")
        canvas.pack(fill="both", expand=True)
        canvas.configure(yscrollcommand=scroll.set)
        rows = tk.Frame(canvas, bg="white")
        win = canvas.create_window((0, 0), window=rows, anchor="nw")
        rows.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", lambda e: canvas.itemconfigure(win, width=e.width))
        self.root.bind(
            "<MouseWheel>",
            lambda e: canvas.yview_scroll(-int(e.delta / 120) * 2, "units")
            if rows.winfo_reqheight() > canvas.winfo_height()
            else None,
        )

        def redraw():
            self.render(canvas.yview()[0])

        def select(parent, k, opts, chosen, callback, width=18):
            keys = list(opts)
            cb = ttk.Combobox(parent, state="readonly", values=list(opts.values()), width=width)
            cb.current(keys.index(chosen))
            cb.grid(row=0, column=k, padx=7, pady=7, sticky="ew")
            cb.bind("<<ComboboxSelected>>", lambda e: callback(keys[cb.current()]))
            cb.bind("<MouseWheel>", lambda e: "break")

        def row(i, weights):
            frame = tk.Frame(rows, bg="#f3f7fb" if i % 2 == 0 else "white")
            frame.pack(fill="x")
            for j, w in enumerate(weights):
                frame.columnconfigure(j, weight=w, uniform="row")
            return frame

        def cell(f, j, text, wrap=190, color=INK, bold=False):
            label(f, text, color, bold, wraplength=wrap).grid(row=0, column=j, padx=8, pady=6, sticky="ew")

        def change(i, key, owner=""):
            p.set_column(i, key, owner)
            redraw()

        label(rows, "  1   核对列匹配     属性不计边。复合列按“对象：内容”拆分。", INK, True).pack(
            fill="x", pady=6
        )
        weights = [20, 22, 18, 19, 21]
        header = row(0, weights)
        for j, title in enumerate(["表头", "本体目标", "取值方式", "识别依据", "原文样例"]):
            cell(header, j, title, color=MUTED, bold=True)
        for i, (key, owner) in enumerate(p.selection):
            if not p.cols[i]:
                continue
            f = row(i + 1, weights)
            cell(f, 0, f"{i + 1}. {p.cols[i] or '空表头'}", 158)
            opts = p.targets if key is not None else {None: "待选择", **p.targets}
            select(f, 1, opts, key, lambda k, n=i: change(n, k) if k is not None else None)
            if key and key.startswith("node:"):
                modes = {"": "整格取值", **{t: "拆分 · " + s for t, s in p.nodes.items() if t != key[5:]}}
                select(f, 2, modes, owner, lambda o, n=i, k=key: change(n, k, o))
            elif key and key.startswith("attr:"):
                opts = {"": "选择所属列", **{k: p.labels[k] for k in p.owners(i)}}

                def assign(k, n=i):
                    p.attributes[n] = k
                    self.update_status()

                select(f, 2, opts, p.attributes[i], assign)
            else:
                cell(f, 2, "—", color=MUTED)
            cell(f, 3, p.tips[i], 150, "#a14d00" if key is None else MUTED)
            sample = " / ".join(p.samples[i]).replace("\n", " ")
            cell(f, 4, sample[:48] + ("…" if len(sample) > 48 else ""), 170)
        label(rows, "  2   核对本体关系     仅统计已启用的有向关系。缺列时可返回上方修改。", INK, True).pack(
            fill="x", pady=(18, 6)
        )
        for i, r in enumerate(p.rels):
            f = row(i, [40, 60])
            cell(f, 0, p.direction(r), 320, INK, True)
            src, dst = p.options(r)
            pair = p.links[r["id"]]
            if not src or not dst or len(src) == len(dst) == 1 and src == dst:
                cell(f, 1, p.state(r), color="#a14d00")
                continue
            line = tk.Frame(f, bg=f.cget("bg"))
            line.grid(row=0, column=1, sticky="ew")
            line.columnconfigure((1, 3), weight=1)
            enabled = tk.BooleanVar(value=pair is not False)

            def toggle(rel=r, var=enabled):
                p.links[rel["id"]] = None if var.get() else False
                p.refresh()
                redraw()

            chk = ttk.Checkbutton(line, text="启用", variable=enabled, command=toggle)
            chk.var = enabled
            chk.grid(row=0, column=0)
            if pair is False:
                cell(line, 1, "已忽略", color=MUTED)
                continue
            selection = (
                list(pair) if pair else [choices[0] if len(choices) == 1 else None for choices in (src, dst)]
            )

            def endpoint(k, j, values=selection, rel=r):
                values[j] = k
                p.links[rel["id"]] = None
                if all(values) and values[0] != values[1]:
                    p.bind(rel, tuple(values))
                self.update_status()

            for j, choices in enumerate((src, dst)):
                opts = {None: ["选择起点", "选择终点"][j], **{k: p.labels[k] for k in choices}}
                select(line, 1 + j * 2, opts, selection[j], lambda k, j=j, fn=endpoint: fn(k, j), width=15)
            cell(line, 2, "→", color=BLUE)
        rows.update_idletasks()
        if rows.winfo_reqheight() > canvas.winfo_height():
            canvas.yview_moveto(position)
        else:
            canvas.configure(yscrollincrement=1)
        self.update_status()

    def update_status(self):
        try:
            self.plan.mapping()
            skipped = sum(not x for x in self.plan.links.values())
            ignored = sum(k == "" for k, _ in self.plan.selection)
            self.status.configure(
                text=f"忽略 {ignored} 列，跳过 {skipped} 项关系定义。确认后运行抽取，写入独立临时 Neo4j 并核验。",
                fg=MUTED,
            )
            self.go.configure(state="normal")
        except ValueError as e:
            self.status.configure(text=str(e), fg="#a14d00")
            self.go.configure(state="disabled")

    def confirm(self):
        if not self.snapshot or self.dest:
            return
        mapping = self.plan.mapping()
        # 运行期间锁定本次预览，避免更改文件或重复提交。
        self.go.configure(state="disabled")
        dlg = tk.Toplevel(self.root)
        dlg.title("正在测试")
        dlg.transient(self.root)
        dlg.protocol("WM_DELETE_WINDOW", lambda: None)
        dlg.geometry(
            f"570x140+{max(0, self.root.winfo_rootx() + 80)}+{max(0, self.root.winfo_rooty() + 100)}"
        )
        dlg.grab_set()
        message = label(dlg, "正在准备…", BLUE, True, wraplength=510)
        message.pack(fill="x", padx=20, pady=18)
        bar = ttk.Progressbar(dlg, mode="indeterminate")
        bar.pack(fill="x", padx=20)
        bar.start()
        events = Queue()

        def work():
            try:
                report = run(self.args, self.snapshot, mapping, lambda s: events.put(("progress", s)))
                events.put(("done", report))
            except Exception as exc:
                events.put(("error", str(exc)))

        def poll():
            try:
                kind, value = events.get_nowait()
            except Empty:
                self.root.after(120, poll)
                return
            if kind == "progress":
                message.configure(text=value)
                self.root.after(30, poll)
                return
            bar.stop()
            dlg.grab_release()
            dlg.destroy()
            if kind == "error":
                if self.args.out and self.args.out.is_dir():
                    value += f"\n已完成阶段的文件保存在 {self.args.out}"
                self.args.out = None
                self.update_status()
                messagebox.showerror("测试未完成", value)
                return
            self.dest = self.args.out
            self.clear()
            self.folder.configure(state="normal")
            self.status.configure(text="报告已保存，临时库已关闭。重新匹配可开始下一轮。", fg=BLUE)
            self.results(value)

        Thread(target=work).start()
        self.root.after(80, poll)

    def results(self, report):
        meta = report["表格"]
        exp, ext, db = meta["预期"], report["抽取"], report["入库"]
        box = self.content
        label(
            box,
            f"  三元组核验{report['判定']}   ·   {meta['文件']}   ·   {meta['数据行']} 行",
            BLUE,
            True,
            12,
        ).pack(fill="x", pady=8)
        label(
            box,
            f"  抽取准确率  {percent(ext['精确率'])}  ({ext['命中']}/{ext['去重三元组']})        Neo4j 抽样召回率  {percent(db['抽样召回率'])}  ({db['抽样命中']}/{db['抽样预期']})",
            INK,
            True,
            13,
        ).pack(fill="x")
        label(
            box,
            f"  抽取遗漏 {ext['遗漏']} 条，多余 {ext['多余']} 条。随机抽取 {len(meta['抽样行号'])} 行，库内来源行不符 {db['来源行不符']} 条。",
            MUTED,
        ).pack(fill="x", pady=6)
        if ext["提示行数"] or meta["待核对数"]:
            label(
                box,
                f"  基准提示 {meta['待核对数']} 条，抽取提示 {ext['提示行数']} 行，其中属性冲突 {ext['属性冲突行数']} 行。请查看结果目录内的明细。",
                "#995100",
            ).pack(fill="x")
        frame = tk.Frame(box, bg="white")
        frame.pack(fill="both", expand=True, padx=12, pady=10)
        headings = ("统计项", "表格预期", "程序抽取", "Neo4j 读回")
        grid = ttk.Treeview(frame, columns=headings, show="headings")
        bar = ttk.Scrollbar(frame, orient="vertical", command=grid.yview)
        grid.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        grid.pack(fill="both", expand=True)
        for i, h in enumerate(headings):
            grid.heading(h, text=h)
            grid.column(h, width=380 if not i else 125, anchor="w" if not i else "center")
        groups = (exp, ext, db)
        for name in ("去重三元组", "关系边数", "关系名称数", "关系定义数"):
            grid.insert("", "end", values=[name] + [g[name] for g in groups])
        for kind in ("分关系", "分类型"):
            for name in sorted(set().union(*(g[kind] for g in groups))):
                grid.insert("", "end", values=[name] + [g[kind].get(name, 0) for g in groups])


def launch(*, example=False):
    root = tk.Tk()
    window = Window(root)
    if example:
        window.load_example()
    root.mainloop()
