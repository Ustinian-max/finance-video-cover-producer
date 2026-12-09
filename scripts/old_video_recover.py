#!/usr/bin/env python3
"""旧视频换封面：把已生成的新封面换进飞书上的旧成片，再（经明确授权）上传到「新封面视频」。

四个子命令，全部可中断续跑：

  status  只读。整段进度汇总（每种状态几条、编号区间、问题明细），看全局用，如 --from 1301 --to 1862。
  plan    只读。列出编号范围内每条：旧视频、对应新封面、目标文件夹、远端是否已有同名。
  run     下载旧视频和新封面，原位替换片头封面帧，成片写到输出目录；抽帧存到 _核对/。
  upload  上传 run 产出且未上传过的成片。远端已有同名文件的一律跳过并报出，不覆盖、不重复上传。
          只有用户明确要求上传时才运行。

默认从 --to 往 --from 倒着做（大编号先做）；「新封面视频」里已有同名的视为已换过，直接跳过。
--limit N：run 本次最多换 N 个编号，按倒序取下一批没做过的，适合分批跑。

    python3 old_video_recover.py plan   --from 1590 --to 1594 --out <输出目录>
    python3 old_video_recover.py run    --from 1590 --to 1594 --out <输出目录>
    python3 old_video_recover.py upload --from 1590 --to 1594 --out <输出目录>

进度记录在 <输出目录>/旧视频换封面清单.json（每条的源 token、成片 SHA256、上传回执）。
仅 macOS：换封面用系统 AVFoundation（scripts/recover.swift，首次运行自动编译到 scripts/bin/）。
"""
import argparse, hashlib, json, re, subprocess, sys, time
from pathlib import Path

HERE = Path(__file__).resolve().parent
_CFG_FILE = HERE.parent / "config" / "old-video-folders.json"   # 含飞书文件夹 token，不进 git
if not _CFG_FILE.exists():
    sys.exit(f"缺少 {_CFG_FILE}：复制同目录的 old-video-folders.example.json 为 old-video-folders.json，"
             "填入负责人发的飞书文件夹 token（或直接放入负责人发的文件）")
CFG = json.loads(_CFG_FILE.read_text())
RATIO = {"横版": "16-9", "竖版": "9-16"}


# ---------- 飞书 ----------
def lark(*args, cwd=None):
    r = subprocess.run(["lark-cli", *args], capture_output=True, text=True, cwd=cwd)
    if r.returncode != 0:
        raise RuntimeError(f"lark-cli {' '.join(args[:2])} 失败：{(r.stderr or r.stdout).strip()[:300]}")
    return json.loads(r.stdout) if r.stdout.strip().startswith("{") else {}


_cache = {}
def list_folder(token, fresh=False):
    if fresh or token not in _cache:
        d = lark("drive", "files", "list", "--as", "user", "--page-all", "--page-limit", "0",
                 "--params", json.dumps({"folder_token": token, "page_size": 200}), "--format", "json")
        _cache[token] = d.get("data", {}).get("files", [])
    return _cache[token]


def folder_for(ranges, no):
    return next((r["token"] for r in ranges if r["from"] <= no <= r["to"]), None)


def parse_old_name(no, name):
    """旧成片文件名 → (标题, 横版/竖版, 版式后面的多余字样)。写法很杂，实测有：
    1599.标题-横版.mp4（标准）/ 1684-标题-横板.mp4 / 1123标题-横版.mp4 / 1168.标题-竖版 (1).mp4 /
    1324.标题-横版-封面.mp4 / 570.标题-横版-剪切版.mp4 / 1130.标题-竖版、.mp4 / 626.标题-竖版（备注）.mp4"""
    m = re.match(rf"^{no}(?!\d)[.\-、 _]?(.+?)-?(横版|横板|竖版|竖板)(.*)\.(mp4|mov)$", name)
    if not m:
        return None
    ori = "横版" if m.group(2).startswith("横") else "竖版"
    return m.group(1).strip(" .-"), ori, m.group(3)


def norm(s):
    return re.sub(r"[\s，,。.、！!？?：:；;“”\"'‘’（）()《》<>【】\-—_·]", "", s)


def same_key(name):
    """远端判重用：去标点、横板/竖板 视同 横版/竖版（人工上传的文件名常有这种写法）。"""
    return norm(name.replace("横板", "横版").replace("竖板", "竖版"))


# ---------- 清单 ----------
def load_manifest(out):
    p = out / "旧视频换封面清单.json"
    return json.loads(p.read_text()) if p.exists() else {"items": {}}


def save_manifest(out, m):
    p = out / "旧视频换封面清单.json"
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(m, ensure_ascii=False, indent=1))
    tmp.replace(p)


def sha256(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


# ---------- 计划 ----------
def plan(lo, hi, asc=False):
    """返回每条 (编号, 版式) 的计划；problem 非空表示这条不能做。"""
    cover_dirs = {f["name"]: f["token"] for f in list_folder(CFG["cover_parent_folder"]) if f["type"] == "folder"}
    rows = []
    nos = range(lo, hi + 1) if asc else range(hi, lo - 1, -1)   # 默认从大到小倒着做
    for no in nos:
        base = {"no": no, "title": "", "ori": "", "problem": ""}
        vf, nf = folder_for(CFG["old_video_folders"], no), folder_for(CFG["new_video_folders"], no)
        if not vf or not nf:
            rows.append({**base, "problem": "编号不在配置的旧视频/新视频文件夹范围内"}); continue
        vids, extra = {}, {}
        for f in list_folder(vf):
            pv = parse_old_name(no, f["name"])
            if not pv:
                continue
            title, ori, junk = pv
            if junk and not re.fullmatch(r"\s*[（(]\d+[)）]", junk) and junk.strip(" 、‘’'") :
                extra.setdefault(ori, []).append(f["name"])       # 「-剪切版」「-封面」等另一个版本
                continue
            # 「(1)」这类重复下载的副本：有正式名就用正式名，副本忽略
            if ori not in vids or not junk:
                vids[ori] = (title, f)
        for ori in list(extra):
            if ori in vids:
                vids[ori] = (vids[ori][0], vids[ori][1], extra[ori])
            elif len(extra[ori]) == 1:                             # 只有这一个，就用它
                f = next(x for x in list_folder(vf) if x["name"] == extra[ori][0])
                vids[ori] = (parse_old_name(no, f["name"])[0], f)
        if not vids:
            rows.append({**base, "problem": "旧视频没找到"}); continue
        ctok = next((cover_dirs[n.format(no=no)] for n in CFG["cover_subfolder_names"] if n.format(no=no) in cover_dirs), None)
        covers = {}
        if ctok:
            for f in list_folder(ctok):
                m = re.match(r"^(.+) (16-9|9-16)\.png$", f["name"])
                if m:
                    # 有的封面文件名前面带了编号（如「1600.标题 16-9.png」），配对时去掉
                    covers[m.group(2)] = (re.sub(rf"^{no}\.", "", m.group(1)), f)
        remote = {same_key(f["name"]) for f in list_folder(nf)}
        for ori in ("横版", "竖版"):
            title = next(iter(vids.values()))[0]
            r = {**base, "title": title, "ori": ori, "target": nf}
            if ori not in vids:
                r["problem"] = "缺旧视频"
            elif len(vids[ori]) == 3:
                r["problem"] = f"旧视频有多个版本，需人工指定：{vids[ori][1]['name']} / " + " / ".join(vids[ori][2])
            elif not ctok:
                r["problem"] = "新封面文件夹没找到（封面还没生成？）"
            elif RATIO[ori] not in covers:
                r["problem"] = f"缺 {RATIO[ori]} 封面"
            elif norm(covers[RATIO[ori]][0]) != norm(vids[ori][0]):
                r["problem"] = f"标题对不上：封面是「{covers[RATIO[ori]][0]}」"
            else:
                name = f"{no}.{vids[ori][0]}-{ori}.mp4"          # 输出统一成标准名
                r.update(video=vids[ori][1], cover=covers[RATIO[ori]][1], name=name,
                         remote_exists=same_key(name) in remote)
            rows.append(r)
    return rows


# ---------- 换封面 ----------
def recover_bin():
    src, binp = HERE / "recover.swift", HERE / "bin" / "recover"
    if not binp.exists() or binp.stat().st_mtime < src.stat().st_mtime:
        binp.parent.mkdir(exist_ok=True)
        print("编译 recover（首次约 30 秒）…", flush=True)
        r = subprocess.run(["swiftc", "-O", str(src), "-o", str(binp)], capture_output=True, text=True)
        if r.returncode != 0:
            sys.exit("编译 recover 失败（需要 macOS + Xcode 命令行工具；在 Codex 沙盒里编译会因工具链/缓存受限失败，需在沙盒外运行本命令）：\n" + r.stderr[-800:])
    return binp


def download(f, dest):
    dest.mkdir(parents=True, exist_ok=True)
    if not (dest / f["name"]).exists():
        lark("drive", "+download", "--as", "user", "--file-token", f["token"], "--output", f["name"], cwd=dest)
    return dest / f["name"]


def frame(binp, video, sec, png):
    subprocess.run([str(binp), "frame", str(video), str(sec), str(png)], capture_output=True)


def cmd_run(lo, hi, out, asc=False, limit=0):
    binp = recover_bin()
    m = load_manifest(out)
    done_nos = []          # 本次实际换了封面的编号（--limit 按编号计数）
    for r in plan(lo, hi, asc):
        key = f"{r['no']}-{r['ori']}"
        if r["problem"]:
            print(f"  跳过 {r['no']} {r['ori']}：{r['problem']}"); continue
        if r.get("remote_exists"):
            print(f"  跳过 {key}：「新封面视频」里已有同名，视为已换过"); continue
        it = m["items"].get(key)
        dst = out / r["name"]
        if it and it.get("status") in ("replaced", "uploaded") and dst.exists() and sha256(dst) == it["sha256"]:
            print(f"  已做过 {key}"); continue
        if limit and r["no"] not in done_nos and len(done_nos) >= limit:
            print(f"  本次已做满 {limit} 个编号，停在 {r['no']} 之前；下次同一命令会从这里接着做"); break
        if r["no"] not in done_nos:
            done_nos.append(r["no"])
        t0 = time.time()
        v = download(r["video"], out / "_下载" / str(r["no"]))
        c = download(r["cover"], out / "_下载" / str(r["no"]))
        p = subprocess.run([str(binp), str(v), str(c), str(dst)], capture_output=True, text=True)
        if p.returncode != 0:
            print(f"  ✗ {key}：{p.stderr.strip().splitlines()[-1]}"); continue
        nframes = re.search(r"片头封面 (\d+) 帧", p.stdout).group(1)
        chk = out / "_核对"; chk.mkdir(exist_ok=True)
        frame(binp, dst, 0.001, chk / f"{r['no']}-{r['ori']}-第1帧.png")
        frame(binp, dst, int(nframes) / 30 + 0.001, chk / f"{r['no']}-{r['ori']}-封面后第1帧.png")
        m["items"][key] = {"no": r["no"], "ori": r["ori"], "title": r["title"], "name": r["name"],
                           "old_video_token": r["video"]["token"], "cover_token": r["cover"]["token"],
                           "cover_frames": int(nframes), "sha256": sha256(dst), "target_folder": r["target"],
                           "status": "replaced", "replaced_at": time.strftime("%Y-%m-%d %H:%M:%S")}
        save_manifest(out, m)
        print(f"  ✓ {key}（封面 {nframes} 帧，{time.time() - t0:.0f}s）", flush=True)


def cmd_upload(lo, hi, out, asc=False, limit=0):
    m = load_manifest(out)
    todo = [it for it in m["items"].values() if lo <= it["no"] <= hi and it["status"] == "replaced"]
    if not todo:
        print("没有待上传的成片（先跑 run，或都已上传）"); return
    for it in sorted(todo, key=lambda x: (x["no"] if asc else -x["no"], x["ori"])):
        key = f"{it['no']}-{it['ori']}"
        dst = out / it["name"]
        if not dst.exists() or sha256(dst) != it["sha256"]:
            print(f"  ✗ {key}：本地成片不在或已变动，重新 run"); continue
        remote = [f for f in list_folder(it["target_folder"], fresh=True) if same_key(f["name"]) == same_key(it["name"])]
        if remote:
            print(f"  ⚠ {key}：远端已有同名文件 {len(remote)} 个（{remote[0]['name']}），跳过（需人工确认是否已是新封面版）"); continue
        it["status"] = "uploading"; save_manifest(out, m)
        try:
            d = lark("drive", "+upload", "--as", "user", "--folder-token", it["target_folder"],
                     "--file", it["name"], "--format", "json", cwd=out)
        except RuntimeError as e:
            # 结果不确定：回读确认，不盲目重传
            hit = [f for f in list_folder(it["target_folder"], fresh=True) if f["name"] == it["name"]]
            it["status"] = "uploaded" if len(hit) == 1 else "replaced"
            if len(hit) == 1:
                it["file_token"] = hit[0]["token"]
            save_manifest(out, m)
            print(f"  ? {key}：上传报错，回读远端 {len(hit)} 个同名 → {'按已上传记' if hit else '未上传'}（{e}）"); continue
        it["file_token"] = (d.get("data") or {}).get("file_token", "")
        it["status"] = "uploaded"; it["uploaded_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        save_manifest(out, m)
        print(f"  ✓ 已上传 {key}", flush=True)
    # 回读核对
    bad = []
    for it in m["items"].values():
        if it["status"] == "uploaded" and lo <= it["no"] <= hi:
            hit = [f for f in list_folder(it["target_folder"], fresh=True) if f["name"] == it["name"]]
            if len(hit) != 1 or (it.get("file_token") and hit[0]["token"] != it["file_token"]):
                bad.append(f"{it['no']}-{it['ori']}（远端同名 {len(hit)} 个）")
    print("回读核对：" + ("全部一致" if not bad else "有问题 → " + "、".join(bad)))


def cmd_plan(lo, hi, out, asc=False, limit=0):
    m = load_manifest(out)
    print("| 编号 | 标题 | 版式 | 状态 |\n|-|-|-|-|")
    for r in plan(lo, hi, asc):
        it = m["items"].get(f"{r['no']}-{r['ori']}", {})
        s = r["problem"] or ("远端已有同名（已换过，跳过）" if r.get("remote_exists") else
                             {"replaced": "已换好待上传", "uploaded": "已上传"}.get(it.get("status"), "可做"))
        print(f"| {r['no']} | {r['title']} | {r['ori']} | {s} |")


def cmd_status(lo, hi, out, asc=False, limit=0):
    """整段进度汇总：每种状态几条、编号区间，加上全部问题条目。适合大范围（如 1301–1862）看全局。"""
    m = load_manifest(out)
    groups = {}
    for r in plan(lo, hi, asc):
        it = m["items"].get(f"{r['no']}-{r['ori']}", {})
        if r["problem"]:
            key = "问题：" + r["problem"].split("：")[0]
        elif r.get("remote_exists"):
            key = "已完成（新封面视频里已有）"
        else:
            key = {"replaced": "本地已换好、待上传", "uploaded": "已上传"}.get(it.get("status"), "可以做")
        groups.setdefault(key, []).append(r)

    def spans(nos):
        nos, out_, s = sorted(set(nos)), [], None
        for i, n in enumerate(nos):
            if s is None: s = n
            if i == len(nos) - 1 or nos[i + 1] != n + 1:
                out_.append(f"{s}" if s == n else f"{s}–{n}"); s = None
        return "、".join(out_)

    print(f"## {lo}–{hi} 进度（{time.strftime('%Y-%m-%d %H:%M')}）\n")
    print("| 状态 | 条数 | 编号 |\n|-|-|-|")
    for k in sorted(groups, key=lambda k: (k.startswith("问题"), k)):
        rs = groups[k]
        print(f"| {k} | {len(rs)} | {spans(r['no'] for r in rs)} |")
    probs = [r for k, rs in groups.items() if k.startswith("问题") for r in rs]
    if probs:
        print("\n### 问题明细\n")
        for r in sorted(probs, key=lambda r: -r["no"]):
            print(f"- {r['no']} {r['ori'] or ''} {r['title']}：{r['problem']}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["status", "plan", "run", "upload"])
    ap.add_argument("--from", dest="lo", type=int, required=True)
    ap.add_argument("--to", dest="hi", type=int, required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--asc", action="store_true", help="从小到大做（默认从大到小倒着做）")
    ap.add_argument("--limit", type=int, default=0, help="run 本次最多换多少个编号（跳过的不算），0=不限")
    a = ap.parse_args()
    if a.hi < a.lo:
        sys.exit("--to 小于 --from")
    out = Path(a.out).resolve(); out.mkdir(parents=True, exist_ok=True)
    {"status": cmd_status, "plan": cmd_plan, "run": cmd_run, "upload": cmd_upload}[a.cmd](a.lo, a.hi, out, a.asc, a.limit)


if __name__ == "__main__":
    main()
