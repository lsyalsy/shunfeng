"""核对分支源码和归档。可选参数是 scan_arrival.py 新生成的目录。"""
from pathlib import Path
import csv, json, hashlib, sys

HERE = Path(__file__).resolve().parent
def load(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))

def rows(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))

def check(value, key):
    if not value:
        raise ValueError(key)

def matrix(path):
    data = rows(path/"summary.csv")
    result = {(r["case"], int(r["agv"])): r for r in data}
    check(len(result)==len(data)==25, path)
    return result

if __name__ == "__main__":
    manifest = load(HERE/"sources.json")
    folder = HERE.parents[1]/"code"
    for name, expected in manifest.items():
        data = (folder/name).read_bytes()
        check(hashlib.sha256(data).hexdigest()==expected, name+" 字节不一致，请检查版本与 Git 换行设置")
    old = matrix(HERE.parent/"主分支验收")
    new = matrix(HERE)
    for key in old:
        for field in ["status","plan_sha256","paths_sha256","window","served","distance"]:
            check(old[key][field]==new[key][field], (key,field))
    check(sum(r["status"]=="pass" for r in new.values())==19,"达标档数异常")
    audit = load(HERE/"deep_checks.json")
    check(all(audit[k]["passed"] for k in ["unittest","selftest","differential","mixed_soc"]), "专项检查")
    replay = audit["replay"]["details"]
    check(len(replay)==25 and all(x["clock_ok"] and x["replay_ok"] and x["same_both"] for x in replay), "回放归档")
    print(f"deep 源码 {len(manifest)} 个文件，归档 19/25 达标，25/25 计划与轨迹摘要一致")
    if len(sys.argv)>1:
        rerun = matrix(Path(sys.argv[1]))
        for key in new:
            for field in ["status","plan_sha256","paths_sha256","window","served","distance"]:
                check(new[key][field]==rerun[key][field], ("复跑差异",key,field))
        print("复跑 25 档状态与运输结果一致")
