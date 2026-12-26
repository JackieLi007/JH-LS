"""本体列与有向关系预览。此模块只看表头和样例，不生成三元组。"""

import re
import unicodedata
from difflib import SequenceMatcher

ALIASES = {
    "系统树节点": ("单机", "设备"),
    "设备名称": ("设备", "单机"),
    "单机名称": ("单机",),
    "功能": ("单机功能",),
    "故障模式名称": ("单机故障模式", "故障模式"),
    "故障原因": ("组件故障模式",),
    "高一层次影响": ("系统故障模式",),
    "高一层级影响": ("系统故障模式",),
    "最终影响": ("总体故障模式",),
    "任务阶段": ("发生阶段",),
    "发生概率等级": ("发生概率",),
    "严重度等级": ("严酷度等级",),
}


def clean(text):
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", text).casefold())


def simplify(text):
    text = text.replace("零部组件", "组件").replace("零部件", "组件").replace("高一层次", "高一层级")
    return re.sub(r"(单机|系统|组件|总体)级", r"\1", text)


def score(header, name):
    a, b = clean(header), clean(name)
    if not a or not b:
        return 0, ""
    if a == b:
        return 100, "同名"
    x, y = simplify(a), simplify(b)
    if x == y:
        return 99, "模糊匹配"
    if y in ALIASES.get(a, ()):
        return 96, "领域别名"

    def level(s):
        return next((k for k in ("单机", "组件", "系统", "总体") if k in s), "")

    if level(x) and level(y) and level(x) != level(y):
        return 0, ""
    if x == y + "名称" or y == x + "名称":
        return 95, "名称简写"
    return round(90 * SequenceMatcher(None, x, y).ratio()), "相似"


def validate(v):
    for field in ("nodeTypes", "relationTypes"):
        items = v.get(field)
        if not isinstance(items, list) or not items:
            raise ValueError(f"本体需要非空的 {field} 数组")
        seen = set()
        for item in items:
            if not isinstance(item, dict) or not all(
                isinstance(item.get(k), str) and item[k].strip() for k in ("id", "name")
            ):
                raise ValueError(f"{field} 缺少有效的 id 或 name")
            if item["id"] in seen:
                raise ValueError(f"{field} ID 重复 {item['id']}")
            seen.add(item["id"])
    ids = {node["id"] for node in v["nodeTypes"]}
    for rel in v["relationTypes"]:
        if rel.get("sourceType") not in ids or rel.get("targetType") not in ids:
            raise ValueError(f"关系“{rel['name']}”端点没有引用本版本的节点 ID")


class Plan:
    def __init__(self, cols, records, version):
        validate(version)
        self.cols = cols
        self.nodes = {x["id"]: x["name"] for x in version["nodeTypes"]}
        self.rels = version["relationTypes"]
        self.targets = {"": "忽略"}
        self.samples, self.tips, self.selection = [], [], []
        names = {}
        for node in version["nodeTypes"]:
            t, label = node["id"], node["name"]
            names["node:" + t] = label
            self.targets["node:" + t] = label + (
                f" ({t})" if list(self.nodes.values()).count(label) > 1 else ""
            )
            for i, attr in enumerate(node.get("attributes") or []):
                key = f"attr:{t}:{i}"
                names[key] = attr["name"]
                self.targets[key] = f"属性 · {label} / {attr['name']}"
        for i, h in enumerate(cols):
            sample = []
            for row in records.values():
                if row[i] and row[i] not in sample:
                    sample.append(row[i])
                if len(sample) == 3:
                    break
            self.samples.append(sample)
            # 多级表头同时比较全路径和末级，明确层级优先。
            parts = h.split(" / ")
            ranked = []
            for key, name in names.items():
                pts, reason = score(h, name)
                if len(parts) > 1 and not (
                    pts == 0 and any(z in h for z in ("组件", "单机", "系统", "总体"))
                ):
                    leaf, why = score(parts[-1], name)
                    if leaf - 5 > pts:
                        pts, reason = leaf - 5, why
                if pts >= 54:
                    ranked.append((pts, key, reason))
            ranked.sort(reverse=True)
            key, owner, tip = "", "", "未匹配"
            if ranked:
                pts, best, reason = ranked[0]
                certain = pts >= 78 and (
                    len(ranked) == 1 or pts - ranked[1][0] >= 8 or (pts >= 99 and ranked[1][0] < 99)
                )
                if certain:
                    key, tip = best, f"{reason} {pts}%"
                else:
                    tip = "待选 · " + "、".join(self.targets[k] for _, k, _ in ranked[:3])
                    key = None
            if key and key.startswith("node:") and sample:
                target = key[5:]
                # 仅在有显式配对文本和唯一合理归属时建议拆分。
                if all(re.search(r"[^:：\s]\s*[:：]\s*[^:：\s]", s) for s in sample):
                    owner_names = {"组件故障模式": "组件", "系统故障模式": "系统", "单机故障模式": "单机"}
                    expected = owner_names.get(simplify(self.nodes[target]))
                    choices = {
                        r["sourceType"]
                        for r in self.rels
                        if r["targetType"] == target
                        and r["sourceType"] != target
                        and (not expected or simplify(self.nodes[r["sourceType"]]) == expected)
                    }
                    if len(choices) == 1 and (expected or "故障" in self.nodes[target]):
                        owner = next(iter(choices))
                        tip += " · 拆分"
            self.selection.append((key, owner))
            self.tips.append(tip)
        self.links = {}
        self.attributes = {}
        self.refresh()

    def set_column(self, i, key, owner=""):
        if (
            key not in self.targets
            or owner
            and (owner not in self.nodes or not key.startswith("node:") or key[5:] == owner)
        ):
            raise ValueError("拆分时需选择不同的所属节点类型")
        self.selection[i] = key, owner
        self.tips[i] = "手动指定"
        self.refresh()

    def refresh(self):
        previous = {r["id"]: self.options(r) for r in self.rels} if hasattr(self, "slots") else {}
        self.slots, self.labels = {}, {}
        for i, (key, owner) in enumerate(self.selection):
            if not key or not key.startswith("node:"):
                continue
            c = f"c{i}"
            self.slots[c] = key[5:]
            self.labels[c] = f"{i + 1}. {self.cols[i]}"
            if owner:
                self.slots[c + ":owner"] = owner
                self.labels[c + ":owner"] = self.labels[c] + "（拆分对象）"
        for i in range(len(self.selection)):
            options = self.owners(i)
            if self.attributes.get(i) not in options:
                self.attributes[i] = options[0] if len(options) == 1 else ""
        for r in self.rels:
            src, dst = self.options(r)
            rid = r["id"]
            old = self.links.get(rid)
            if old and previous.get(rid) == (src, dst):
                continue
            if old is False:
                continue
            self.links[rid] = (src[0], dst[0]) if len(src) == len(dst) == 1 and src != dst else None

    def owners(self, i):
        key = self.selection[i][0] or ""
        if not key.startswith("attr:"):
            return []
        node = key[5:].rsplit(":", 1)[0]
        return [slot for slot, kind in self.slots.items() if kind == node]

    def options(self, r):
        return tuple(
            [k for k, t in self.slots.items() if t == r[end]] for end in ("sourceType", "targetType")
        )

    def direction(self, r):
        return f"{self.nodes[r['sourceType']]} → {r['name']} → {self.nodes[r['targetType']]}"

    def state(self, r):
        src, dst = self.options(r)
        pair = self.links[r["id"]]
        if not src or not dst or len(src) == len(dst) == 1 and src == dst:
            return "缺少可用列，跳过"
        if pair is False:
            return "已忽略"
        if pair is None:
            return "待选择起止列"
        return " → ".join(self.labels[k] for k in pair)

    def bind(self, r, pair):
        src, dst = self.options(r)
        if pair and (pair[0] not in src or pair[1] not in dst or pair[0] == pair[1]):
            raise ValueError("请按本体方向选择不同的起止列")
        self.links[r["id"]] = pair or False

    def mapping(self):
        bindings, cols = [], []
        for i, (key, owner) in enumerate(self.selection):
            if not self.cols[i]:
                continue
            if key is None:
                raise ValueError(f"第 {i + 1} 列有多个候选或相似度低，请指定类型或选择忽略")
            cols.append(
                dict(columnId=f"c{i}", targetKey=key, ownerTypeId=owner, mode="pair" if owner else "value")
            )
            if key.startswith("attr:"):
                if self.attributes[i] not in self.owners(i):
                    raise ValueError(f"第 {i + 1} 列属性缺少唯一归属，请选择所属列或忽略此属性")
                cols[-1]["ownerColumnId"] = self.attributes[i]
        for r in self.rels:
            pair = self.links[r["id"]]
            src, dst = self.options(r)
            if pair is None and src and dst and not (len(src) == len(dst) == 1 and src == dst):
                raise ValueError(f"请为 {self.direction(r)} 指定起止列或忽略")
            if pair:
                bindings.append(dict(relationId=r["id"], sourceColumnId=pair[0], targetColumnId=pair[1]))
        if not bindings:
            raise ValueError("没有可统计的关系。请检查列类型和拆分对象，至少保留一条本体关系。")
        return dict(appliedMappings=cols, relationMappings=bindings)


def choose(labels, prompt):
    for i, s in enumerate(labels, 1):
        print(f"  {i}. {s}")
    n = input(prompt).strip()
    if not n.isdecimal() or not 1 <= int(n) <= len(labels):
        raise ValueError("请选择列表内的编号")
    return int(n) - 1


def confirm_cli(plan):
    while True:
        print("\n表头匹配预览（属性不计边）")
        for i, (key, owner) in enumerate(plan.selection):
            subject = plan.nodes[owner] + "：" if owner else ""
            if key and key.startswith("attr:"):
                subject = plan.labels.get(plan.attributes[i], "待选所属列") + " · "
            sample = " / ".join(plan.samples[i]).replace("\n", " ")[:54]
            print(
                f"  c{i + 1}  {plan.cols[i]} → {subject}{plan.targets.get(key, '待选择')}  [{plan.tips[i]}]  {sample}"
            )
        print("\n本体关系及对应列")
        for i, r in enumerate(plan.rels, 1):
            print(f"  r{i}  {plan.direction(r)}  [{plan.state(r)}]")
        cmd = (
            input("\n输入 c1 修改第 1 列，r1 修改第 1 条关系，Y 确认并运行测试，回车取消 > ").strip().lower()
        )
        try:
            if cmd in ("y", "yes", "确认"):
                return plan.mapping()
            if cmd in ("", "n", "q", "取消", "no"):
                return None
            if not re.fullmatch(r"[cr][1-9]\d*", cmd):
                raise ValueError("请输入列或关系编号")
            i = int(cmd[1:]) - 1
            if cmd.startswith("c"):
                print(plan.cols[i])
                key = list(plan.targets)[choose(list(plan.targets.values()), "目标编号 > ")]
                owner = ""
                if key.startswith("node:"):
                    choices = [""] + [t for t in plan.nodes if t != key[5:]]
                    owner = choices[
                        choose(
                            ["整格取值"] + ["拆分对象 · " + plan.nodes[t] for t in choices[1:]],
                            "取值方式编号 > ",
                        )
                    ]
                plan.set_column(i, key, owner)
                options = plan.owners(i)
                if len(options) > 1:
                    plan.attributes[i] = options[choose([plan.labels[k] for k in options], "所属列编号 > ")]
            else:
                r = plan.rels[i]
                src, dst = plan.options(r)
                if not src or not dst or len(src) == len(dst) == 1 and src == dst:
                    raise ValueError("缺少起止列，请先修改表头匹配")
                start = choose(["忽略关系"] + [plan.labels[k] for k in src], "起点编号 > ")
                if start:
                    end = choose([plan.labels[k] for k in dst], "终点编号 > ")
                    plan.bind(r, (src[start - 1], dst[end]))
                else:
                    plan.bind(r, False)
        except (IndexError, ValueError) as e:
            print("无法确认或修改。", e)
