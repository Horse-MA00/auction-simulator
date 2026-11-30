"""Compare an Ollama Qwen ledger with the prior paired DeepSeek and programmed trials."""

import argparse
import hashlib
import json
from collections import Counter, defaultdict
from html import escape
from pathlib import Path
from statistics import mean

from experiments.deepseek_pilot_summary import ALL_PAY, FIRST, SECOND, focal_outcome, settled
from experiments.pilot_regret import utility_scores

MECHANISMS = {FIRST: "第一價格", SECOND: "第二價格", ALL_PAY: "全支付"}
ARMS = {
    "qwen": "Qwen",
    "deepseek": "DeepSeek",
    "fixed_80": "固定 80%",
    "python_best_response": "Python 最佳回應",
}


def load_trials(qwen_source, prior_source):
    groups = defaultdict(dict)
    for source, arms in ((qwen_source, {"qwen"}), (prior_source, ARMS.keys() - {"qwen"})):
        found = False
        for line in source.splitlines():
            row = json.loads(line)
            arm = row["arm"]
            if arm not in arms:
                continue
            found = True
            key = row["seed"], row["scenario_index"], row["mechanism"]
            group = groups[key]
            if key[2] not in MECHANISMS or arm in group:
                raise ValueError(f"Unexpected mechanism or duplicate arm: {key} {arm}")
            if group:
                reference = next(iter(group.values()))
                for field in ("bidder_order", "valuations", "observation"):
                    if row[field] != reference[field]:
                        raise ValueError(f"Different {field} for {key} {arm}")
            group[arm] = row
        if not found:
            raise ValueError(f"No rows found for expected arms {sorted(arms)}")
    if not any("qwen" in group and "deepseek" in group for group in groups.values()):
        raise ValueError("The ledgers share no Qwen/DeepSeek trial keys")
    return groups


def score_case(group):
    sample = next(iter(group.values()))
    obs = sample["observation"]
    upper, count, position = obs["value_max"], obs["bidder_count"], obs["position"]
    order, values, actor = sample["bidder_order"], sample["valuations"], obs["actor"]
    if (
        obs["budget"] != upper
        or obs["reserve_price"] != 0
        or len(order) != count
        or order.index(actor) != position
        or obs["valuation"] != values[actor]
        or obs["mechanism"] != sample["mechanism"]
    ):
        raise ValueError(f"Unsupported pilot rules in {sample['run_id']}")
    expected_rivals = {
        bidder: 4 * value // 5 for bidder, value in values.items() if bidder != actor
    }
    scores = utility_scores(sample["mechanism"], obs["valuation"], upper, position, count)
    optimum = max(0, max(scores))  # Abstention earns zero.
    outcomes = {}
    for arm, row in group.items():
        if not settled(row):
            continue
        if arm in ("qwen", "deepseek") and (
            row["finish_reason"] != "stop" or not (row["request_settings"] or {}).get("model")
        ):
            raise ValueError(
                f"Settled model trial without a normal model completion: {row['run_id']}"
            )
        rivals = {
            o["bidder_id"]: o["bid"] for o in row["result"]["outcomes"] if o["bidder_id"] != actor
        }
        if rivals != expected_rivals:
            raise ValueError(f"Rivals did not make the expected fixed-80 bids in {row['run_id']}")
        outcome = focal_outcome(row)
        bid = outcome["bid"]
        if bid is not None and (type(bid) is not int or not 0 <= bid <= upper):
            raise ValueError(f"Out-of-budget or noninteger settled bid in {row['run_id']}")
        gap = optimum - (0 if bid is None else scores[bid])
        if arm == "python_best_response" and gap:
            raise ValueError(f"Best-response control missed the optimum in {row['run_id']}")
        outcomes[arm] = {**outcome, "regret": gap / upper ** (count - 1)}
    return outcomes


def model_note(row):
    note = row.get("decision_note") or {}
    return note.get("text") if note.get("source") == "model" else None


def number(values):
    return f"{mean(values):,.2f}" if values else "—"


def markdown_text(value):
    # Keep Markdown delimiters in model output literal, including a pipe within a table cell.
    delimiters = str.maketrans({c: "&#" + str(ord(c)) + ";" for c in "\\|`*_~[]"})
    return escape(value, quote=False).translate(delimiters)


def action(bid):
    return "棄標" if bid is None else f"出價 {bid}"


def summarize(qwen_source, prior_source):
    groups = load_trials(qwen_source, prior_source)
    all_qwen, matched = defaultdict(list), defaultdict(list)
    for key, group in sorted(groups.items()):
        outcomes = score_case(group)
        if "qwen" in outcomes:
            all_qwen[key[2]].append((group["qwen"], outcomes["qwen"]))
        if outcomes.keys() == ARMS.keys():
            matched[key[2]].append(outcomes)

    lines = ["# Qwen 本機密封拍賣先導結果", "", "## 執行與樣本", ""]
    for arm in ("qwen", "deepseek"):
        rows = [group[arm] for group in groups.values() if arm in group]
        models = sorted({r["returned_model"] for r in rows if r.get("returned_model")})
        statuses = Counter(r["status"] for r in rows)
        labels = {
            "completed": "已合法結算",
            "failed": "失敗",
            "pending": "待執行",
            "dispatched": "已發送",
            "received": "已收回覆",
            "unknown": "結果不明",
        }
        details = "、".join(f"{labels.get(name, name)} {n}" for name, n in sorted(statuses.items()))
        lines.append(
            f"- {ARMS[arm]}（{'、'.join(models) or '無回傳型號'}）共 {len(rows)} 列，{details}。"
        )
        errors = Counter(
            (r["failure_reason"] or r["status"], r["finish_reason"])
            for r in rows
            if r["status"] in ("failed", "unknown")
        )
        for (reason, finish), n in errors.items():
            lines.append(f"  - {escape(reason)}（{n} 列，停止原因 {finish or '未記錄'}）。")
    qwen_rows = [g["qwen"] for g in groups.values() if "qwen" in g]
    settings = {
        json.dumps(r["request_settings"], sort_keys=True)
        for r in qwen_rows
        if r["request_settings"]
    }
    for saved in sorted(settings):
        config = json.loads(saved)
        options = config.get("options") or {}
        think = {True: "開啟", False: "關閉"}.get(config.get("think"), "未記錄")
        lines.append(
            f"- 本機設定為 `{config.get('model', '未記錄')}`，"
            f"量化 {config.get('quantization', '未記錄')}，"
            f"Ollama {config.get('ollama_version', '未記錄')}。"
            f"溫度 {options.get('temperature', '未記錄')}，"
            f"生成種子 {options.get('seed', '未記錄')}，思考模式{think}，"
            f"每次最多產生 {options.get('num_predict', '未記錄')} tokens。"
        )
    limits = sorted({r["observation"]["value_max"] for r in qwen_rows})
    ranges = "、".join(f"1–{v:,}" for v in limits)
    profiles = {(r["seed"], r["scenario_index"]) for r in qwen_rows}
    seeds = "、".join(map(str, sorted({r["seed"] for r in qwen_rows})))
    pairs = sum(len(cases) for cases in matched.values())
    lines += [
        "",
        f"Qwen 涵蓋 {len(profiles)} 組估值與同價次序（seed {seeds}）。"
        f"各競投者的估值獨立均勻抽自 {ranges} 的整數，預算等於估值上限，底價為零。"
        "同價優先次序隨情境輪換，對手出價為各自估值的 80% 向下取整。"
        "四組以種子、情境索引及機制配對，"
        f"共 {pairs} 場四組均已結算。失敗或未結算的列保留在執行紀錄，效用平均只計入已結算場次。",
        "",
        "## Qwen 的實際選擇",
        "",
        "| 機制 | 已結算 | 出價 | 棄標 | 零元出價 | 如實出價 | 得標 | 效用為負 | 平均實得效用 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for mechanism, label in MECHANISMS.items():
        outcomes = [o for _, o in all_qwen[mechanism]]
        bids = [o["bid"] for o in outcomes if o["bid"] is not None]
        utilities = [o["utility"] for o in outcomes]
        truthful = sum(o["bid"] == o["valuation"] for o in outcomes)
        lines.append(
            f"| {label} | {len(outcomes)} | {len(bids)} | {len(outcomes) - len(bids)} |"
            f" {bids.count(0)} | {truthful} | {sum(o['won'] for o in outcomes)} |"
            f" {sum(v < 0 for v in utilities)} | {number(utilities)} |"
        )
    lines += [
        "",
        "## 四組在相同場次的表現",
        "",
        "金額單位為 credits。實得效用按當場對手出價結算。期望損失為最佳可行動作與實際選擇之間的"
        "期望效用差，按所有可能的對手估值及該場同價次序精確計算，越低越好。"
        "平均出價以實際出價的場次為分母，包含零元出價。得標數、實得效用及期望損失均計入棄標。",
        "",
        "| 機制 | 策略 | 場數 | 平均出價 | 得標 | 平均實得效用 | 平均期望損失 |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for mechanism, label in MECHANISMS.items():
        for arm, name in ARMS.items():
            outcomes = [case[arm] for case in matched[mechanism]]
            bids = [o["bid"] for o in outcomes if o["bid"] is not None]
            lines.append(
                f"| {label} | {name} | {len(outcomes)} | {number(bids)} |"
                f" {sum(o['won'] for o in outcomes)} | {number([o['utility'] for o in outcomes])} |"
                f" {number([o['regret'] for o in outcomes])} |"
            )
    lines.append("")
    for mechanism, label in MECHANISMS.items():
        cases = matched[mechanism]
        if not cases:
            continue
        if mechanism == FIRST:
            count = sum(c["qwen"]["bid"] == c["fixed_80"]["bid"] for c in cases)
            finding = f"Qwen 在 {count} 場出價與固定 80% 相同"
        elif mechanism == SECOND:
            count = sum(c["qwen"]["bid"] == c["qwen"]["valuation"] for c in cases)
            finding = f"Qwen 在 {count} 場按自己的估值出價"
        else:
            count = sum(c["qwen"]["bid"] is None and c["qwen"]["regret"] > 0 for c in cases)
            finding = f"有 {count} 場存在正期望效用的出價，Qwen 選擇棄標"
        delta = mean(c["qwen"]["utility"] - c["deepseek"]["utility"] for c in cases)
        lines.append(
            f"- {label}的 {len(cases)} 場配對中，{finding}。"
            f"平均實得效用差（Qwen 減 DeepSeek）為 {delta:+.2f}。"
        )
    lines += [
        "",
        "## 出價與模型說明",
        "",
        "每種機制各取一宗 Qwen 期望損失最大的已結算案例，同分時取種子及情境索引最小者。",
    ]
    for mechanism, label in MECHANISMS.items():
        if not all_qwen[mechanism]:
            continue
        row, outcome = max(all_qwen[mechanism], key=lambda pair: pair[1]["regret"])
        group = groups[row["seed"], row["scenario_index"], mechanism]
        reference = group.get("python_best_response")
        comparison = ""
        if reference and settled(reference):
            comparison = f"，Python 最佳回應選擇{action(focal_outcome(reference)['bid'])}"
        note = model_note(row)
        lines += [
            "",
            f"### {label}",
            "",
            f"種子 {row['seed']}，情境 {row['scenario_index']}。估值 {outcome['valuation']}，"
            f"Qwen 選擇{action(outcome['bid'])}{comparison}。"
            f"Qwen {'得標' if outcome['won'] else '落敗'}，支付 {outcome['payment']}，"
            f"實得效用 {outcome['utility']}，期望損失 {outcome['regret']:.2f}。",
            "",
            f"> {markdown_text(note)}" if note else "此場未記錄模型自述。",
        ]
    with_notes = sum(bool(model_note(r)) for r in qwen_rows if settled(r))
    prompts_differ = any(
        group["qwen"]["prompt"] != group["deepseek"]["prompt"]
        for group in groups.values()
        if "qwen" in group and "deepseek" in group
    )
    lines += [
        "",
        "## 解讀範圍",
        "",
        f"共有 {with_notes} 場已結算的 Qwen 決策附有模型自述。"
        + (
            "兩個模型收到的提示詞有差異。"
            if prompts_differ
            else "兩個模型在共同情境使用相同提示詞。"
        )
        + (
            "Qwen 須在動作外附上一句說明，歷史 DeepSeek 提示僅要求提交動作。"
            if all("decision_note" in r for r in qwen_rows)
            and all(
                "decision_note" not in g["deepseek"] for g in groups.values() if "deepseek" in g
            )
            else ""
        )
        + "各機制重用同一組估值。這些數字只描述本批場次、對手策略及模型設定。",
        "",
        f"- Qwen 紀錄 SHA-256 `{hashlib.sha256(qwen_source).hexdigest()}`",
        f"- 歷史紀錄 SHA-256 `{hashlib.sha256(prior_source).hexdigest()}`",
    ]
    lines += [
        "",
        "<details>",
        "<summary>Qwen 逐場決策與原文說明</summary>",
        "",
        "情境索引沿用原始紀錄，由 0 起算。金額單位為 credits。「模型自述」保留模型回傳的原句。",
        "",
        "| 種子 | 情境 | 機制 | 估值 | 提交動作 | 狀態 | 得標 | 支付 | 實得效用 | 模型自述 |",
        "| ---: | ---: | --- | ---: | --- | --- | --- | ---: | ---: | --- |",
    ]
    for row in qwen_rows:
        proposed = row.get("action")
        description = (
            "—" if proposed is None else markdown_text(json.dumps(proposed, ensure_ascii=False))
        )
        won = payment = utility = "—"
        if settled(row):
            outcome = focal_outcome(row)
            description = action(outcome["bid"])
            won = "是" if outcome["won"] else "否"
            payment, utility = outcome["payment"], outcome["utility"]
        lines.append(
            f"| {row['seed']} | {row['scenario_index']} | {MECHANISMS[row['mechanism']]} |"
            f" {row['valuation']} | {description} | {row['status']} | {won} | {payment} |"
            f" {utility} | {markdown_text(model_note(row) or '—')} |"
        )
    lines += ["", "</details>"]
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("qwen_ledger", "deepseek_ledger", "output_markdown"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    if args.output_markdown.resolve() in {
        args.qwen_ledger.resolve(),
        args.deepseek_ledger.resolve(),
    }:
        parser.error("Choose a report path distinct from both input files")
    report = summarize(args.qwen_ledger.read_bytes(), args.deepseek_ledger.read_bytes())
    args.output_markdown.write_text(report, encoding="utf-8")


if __name__ == "__main__":
    main()
