"""Evolve the print session as a finite program, never as model-supplied JS.

The graph is the editable object. Only this operator-owned compiler can produce
code, and every control-flow path has a statically bounded inference cost.
"""
import copy
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import re

from model_http import config, decode, fetch_json, plain_completion

# Both the anchor and the full module digest are checked on every recompile.
BASE = "2175d4ef778df5a818e2a7a6a167f53d594c4d704a1b38a0589bee58a5f5abe6"
START = ('initialMessage&&await session.prompt(initialMessage,{images:initialImages});'
         'for(let message of messages)await session.prompt(message);')
END = 'return exitCode}catch(error){return console.error(error instanceof Error?error.message:String(error)),1}finally{await disposeRuntime();'
MAX_NODES = 24
MAX_EXTRA = 2
FORMATS = {"json": "```json", "bare": "```", "upper": "```JSON", "tilde": "~~~json"}
FAILURES = {"empty-edits", "stale-context", "ambiguous-context", "no-change", "overlap"}
SIGNALS = FAILURES | set(FORMATS)
TASK = {"large-task", "multi-file", "retry"}
PROMPTS = {
    "replan": "Reconsider the edit using the original files and requested behavior. "
              "Return only one valid edits object. Use unique verbatim context.",
    "anchors": "Rebuild the edit using larger, unique anchors copied exactly from the source. "
               "Do not overlap edits. Return only an edits object.",
    "alternative": "Try a different minimal change, preserving existing behavior and exact source text. "
                   "Return only an edits object.",
    "plan": "Draft a minimal solution. Check the affected files and boundary conditions before finalizing.",
    "critic": "Critically compare the current draft to the original files. Check uniqueness, "
              "compatibility and side effects. Identify a better solution inside the original scope.",
    "finalize": "Produce the final proposal for the original task. Return only an edits object.",
}
STRATEGIES = {"replan", "anchors", "alternative"}
SEED = {"entry": "initial", "nodes": {"initial": {"op": "propose", "next": "done"},
                                      "done": {"op": "emit"}}}


def require(ok):
    if not ok:
        raise ValueError("invalid or unauthorised Pi session graph")


def _name(value):
    return isinstance(value, str) and re.fullmatch(r"[a-z][a-z0-9-]{0,23}", value)


def _edges(node):
    if node["op"] == "branch":
        return [node["yes"], node["no"]]
    return [] if node["op"] == "emit" else [node["next"]]


def extra_turns(graph):
    """Reject malformed nodes, dangling or dead code, cycles and any unsafe path."""
    require(isinstance(graph, dict) and set(graph) == {"entry", "nodes"} and _name(graph["entry"]))
    nodes = graph["nodes"]
    require(isinstance(nodes, dict) and 1 <= len(nodes) <= MAX_NODES and graph["entry"] in nodes)
    for name, node in nodes.items():
        require(_name(name) and isinstance(node, dict) and _name(node.get("op")))
        op = node["op"]
        if op == "branch":
            require(set(node) == {"op", "if", "yes", "no"} and _name(node["if"])
                    and node["if"] in TASK | SIGNALS | {"applicable"} and node["yes"] != node["no"])
        elif op == "unwrap":
            formats = node.get("formats")
            require(set(node) == {"op", "formats", "next"} and isinstance(formats, list)
                    and 1 <= len(formats) <= len(FORMATS) and all(_name(k) and k in FORMATS for k in formats)
                    and len(set(formats)) == len(formats))
        elif op == "replan":
            require(set(node) in ({"op", "next"}, {"op", "next", "strategy"})
                    and _name(node.get("strategy", "replan")) and node.get("strategy", "replan") in STRATEGIES)
        elif op == "emit":
            require(set(node) == {"op"})
        else:
            require(op in {"plan", "propose", "critic", "save", "restore"} and set(node) == {"op", "next"})
        require(all(_name(k) and k in nodes for k in _edges(node)))

    seen, stack = set(), set()

    @lru_cache(maxsize=None)
    def walk(name, phase, saved):
        require(name not in stack)
        stack.add(name)
        seen.add(name)
        node = nodes[name]
        op = node["op"]
        if phase == "critic":
            require(op == "replan")
        if op == "branch":
            require(phase == "draft" or node["if"] in TASK)
        elif op == "plan":
            require(phase == "start")
            phase = "planned"
        elif op == "propose":
            require(phase in ("start", "planned"))
            phase = "draft"
        else:
            require(phase == "draft" or (phase == "critic" and op == "replan"))
            if op == "save":
                saved = True
            if op == "restore":
                require(saved)
            phase = "critic" if op == "critic" else "draft"
        cost = int(op in {"plan", "critic", "replan"})
        cost += max((walk(other, phase, saved) for other in _edges(node)), default=0)
        require(cost <= MAX_EXTRA)
        stack.remove(name)
        return cost

    cost = walk(graph["entry"], "start", False)
    require(len(seen) == len(nodes))
    return cost


def validate(graph):
    extra_turns(graph)
    return graph


def _signature(answer, files):
    """Classify only already scoped, structurally complete edit envelopes."""
    if not isinstance(answer, dict) or set(answer) != {"edits"}:
        return None
    edits = answer["edits"]
    if not isinstance(edits, list) or len(edits) > 32:
        return None
    if not edits:
        return "empty-edits"
    spans = {}
    result = "applicable"
    for edit in edits:
        if (not isinstance(edit, dict) or set(edit) != {"path", "before", "after"}
                or any(not isinstance(v, str) or "\0" in v for v in edit.values())):
            return None
        path, before, after = edit["path"], edit["before"], edit["after"]
        if path not in files or not before:
            return None
        source = files[path]
        i = source.find(before)
        j = i + len(before)
        if before == after:
            result = "no-change"
        elif i < 0:
            result = "stale-context"
        elif source.find(before, i + 1) >= 0:
            result = "ambiguous-context"
        elif any(i < end and j > start for start, end in spans.get(path, [])):
            result = "overlap"
        else:
            spans.setdefault(path, []).append((i, j))
    return result


def detect(raw, files):
    """Return a symbolic observation, without persisting model or product text."""
    try:
        lines = raw.decode().strip().splitlines()
        for key, opening in FORMATS.items():
            if len(lines) >= 3 and lines[0] == opening and lines[-1] == opening[:3]:
                return key if _signature(decode("\n".join(lines[1:-1])), files) == "applicable" else None
        signal = _signature(decode(raw), files)
        return signal if signal in FAILURES else None
    except (ValueError, TypeError, RecursionError, AttributeError):
        return None


def _insert(graph, op, **fields):
    nodes = graph["nodes"]
    name = "n" + str(len(nodes))
    while name in nodes:
        name = "n" + str(int(name[1:]) + 1)
    nodes[name] = {"op": op, **fields}
    return name


def _prune(graph):
    reachable, todo = set(), [graph["entry"]]
    while todo:
        key = todo.pop()
        if key not in reachable:
            reachable.add(key)
            todo.extend(_edges(graph["nodes"][key]))
    graph["nodes"] = {k: v for k, v in graph["nodes"].items() if k in reachable}
    return graph


def _rewrite(parent, signals, strategy, planning=None):
    """Splice new subgraphs into the old topology, retaining unrelated paths."""
    graph = copy.deepcopy(parent)
    nodes = graph["nodes"]
    terminal = next(k for k, v in nodes.items() if v["op"] == "emit")
    prior = list(nodes.values())
    if planning:
        entry = graph["entry"]
        plan = _insert(graph, "plan", next=entry)
        graph["entry"] = _insert(graph, "branch", **{"if": planning, "yes": plan, "no": entry})

    for signal in sorted(set(signals) & FAILURES):
        route = [n for n in prior if n.get("if") == signal]
        prompt = "anchors" if signal in {"stale-context", "ambiguous-context", "overlap"} else "replan"
        if strategy == "alternate" or (route and strategy == "direct"):
            prompt = "alternative"
        repaired = _insert(graph, "replan", strategy=prompt, next=terminal)
        if strategy == "critique" or (route and strategy == "deepen"):
            repaired = _insert(graph, "critic", next=repaired)
        if strategy == "fallback":
            again = _insert(graph, "replan", strategy="alternative", next=terminal)
            nodes[repaired]["next"] = _insert(graph, "branch", **{
                "if": "applicable", "yes": terminal, "no": again})
        if route:
            for gate in route:
                gate["yes"] = repaired
        else:
            for proposal in prior:
                if proposal["op"] == "propose":
                    proposal["next"] = _insert(graph, "branch", **{
                        "if": signal, "yes": repaired, "no": proposal["next"]})

    # Normalisation applies to the final output of every branch including
    # repair. It cannot make surrounding prose or multiple documents executable.
    formats = set(signals) & FORMATS.keys()
    for node in prior:
        if node["op"] == "unwrap":
            formats.update(node["formats"])
    if formats:
        for key, node in list(nodes.items()):
            if node["op"] == "unwrap" and nodes[node["next"]]["op"] == "emit":
                node["formats"] = sorted(formats)
            elif node["op"] == "emit":
                # Retarget incoming edges, sharing a single existing normaliser.
                parents = [(n, edge) for n in nodes.values() if n["op"] != "unwrap"
                           for edge in ("next", "yes", "no") if n.get(edge) == key]
                if parents:
                    existing = next((k for k, v in nodes.items()
                                     if v["op"] == "unwrap" and v["next"] == key), None)
                    norm = existing or _insert(graph, "unwrap", formats=sorted(formats), next=key)
                    for n, edge in parents:
                        n[edge] = norm
    return _prune(graph)


def _parent(current):
    if current is None:
        return SEED
    if isinstance(current, list):
        require(all(isinstance(k, str) and k in SIGNALS for k in current))
        return validate(_rewrite(SEED, current, "direct"))
    return validate(current)


def _evidence(evidence, budget):
    require(type(budget) is int and 0 <= budget <= MAX_EXTRA
            and isinstance(evidence, (list, tuple, set, frozenset))
            and 1 <= len(evidence) <= len(SIGNALS)
            and all(isinstance(k, str) and k in SIGNALS for k in evidence))
    return sorted(set(evidence))


def candidates(current, evidence, limit=4, max_extra_turns=2):
    """Generate budget-feasible structural neighbours; fixed replay decides."""
    require(type(limit) is int and 1 <= limit <= 8)
    parent = _parent(current)
    signals = _evidence(evidence, max_extra_turns)
    if max_extra_turns == 0:
        signals = sorted(set(signals) & FORMATS.keys())
    if not signals:
        return []
    changes = [("deepen", None), ("direct", None)]
    if set(signals) & FAILURES:
        changes.extend([("direct", "retry"), ("fallback", None), ("critique", None),
                        ("direct", "multi-file"), ("alternate", None), ("direct", "large-task")])
    results = []
    for strategy, planning in changes:
        graph = _rewrite(parent, signals, strategy, planning)
        try:
            if graph != parent and graph not in results and extra_turns(graph) <= max_extra_turns:
                results.append(graph)
        except ValueError:
            continue
        if len(results) >= limit:
            break
    return results


def _compact(data):
    return json.dumps(data, ensure_ascii=True, sort_keys=True, separators=(",", ":"))


def model_graph(config_path, current, evidence, max_extra_turns=2):
    """An explicitly enabled planner sees only graph structure and signal IDs."""
    signals = _evidence(evidence, max_extra_turns)
    parent = _parent(current)
    previous = os.environ.get("FACTORY_MODEL_CONFIG")
    try:
        os.environ["FACTORY_MODEL_CONFIG"] = str(Path(config_path).resolve(strict=True))
        url, headers, model, provider = config()
    finally:
        if previous is None:
            os.environ.pop("FACTORY_MODEL_CONFIG", None)
        else:
            os.environ["FACTORY_MODEL_CONFIG"] = previous
    require(provider is None and url.endswith("/chat/completions"))
    system = (
        'Design a new bounded Pi session graph to repair observed failures. Output only JSON '
        '{"entry":"start","nodes":{"start":{"op":"propose","next":"done"},"done":{"op":"emit"}}}. '
        'Replace this example with your design. Use 1-24 reachable nodes, acyclic, lowercase IDs. '
        'Each path has exactly one propose, then ends in emit. All except emit and branch use next. '
        'Before propose, optional plan. After propose, save, restore (only after save), critic '
        '(must lead directly to replan), replan (ask for another draft), unwrap (formats list '
        'from json,bare,upper,tilde). Each plan, critic, replan costs one extra turn. '
        'Branch nodes use op, if, yes and no only. Task tests: multi-file, retry, large-task. '
        'After propose also test applicable or an observed failure signal. Never add code or prompts.')
    payload = {"model": model, "stream": False, "max_tokens": 1536, "response_format": {"type": "json_object"},
               "messages": [{"role": "system", "content": system},
                            {"role": "user", "content": _compact({"graph": parent, "signals": signals,
                                                                 "max_extra_turns": max_extra_turns})}]}
    result = decode(plain_completion(fetch_json(url, headers, payload, timeout=25)))
    require(result != parent and extra_turns(result) <= max_extra_turns)
    return result


# All executable primitives are operator-owned. The model can connect them and
# choose predicates, but it can never supply a prompt, command, URL or filename.
_ENGINE = r"""
const input = [initialMessage,...messages].filter(Boolean);
if (input.length !== 1 || initialImages?.length) throw Error("single Pi task required");
const {task} = JSON.parse(input[0]), files = task.files;
const traits = {
  "multi-file": Object.keys(files).length > 1,
  "large-task": Object.values(files).reduce((n, s) => n + s.length, 0) >= 4096,
  "retry": typeof task.previous === "string" && task.previous.length > 0,
};
let turns = 0;
async function ask(request) {
  if (++turns > budget) throw Error("Pi session exhausted");
  await session.prompt(request);
  const msg = session.state.messages.at(-1);
  const parts = msg?.content?.filter(p => p.type === "text");
  if (msg?.role !== "assistant" || msg.stopReason !== "stop" ||
      parts.length !== 1 || typeof parts[0].text !== "string" ||
      parts[0].text.length > 262144) throw Error("incomplete Pi turn");
  return parts[0].text;
}
function diagnose(text) {
  let answer;
  try { answer = JSON.parse(text); } catch { return null; }
  if (!answer || typeof answer !== "object" || Object.keys(answer).length !== 1 ||
      !Array.isArray(answer.edits) || answer.edits.length > 32) return null;
  // A valid envelope contains exactly 1 + 3*N keys. Counting delimiters
  // outside strings catches duplicates discarded by JSON.parse.
  let keys = 0, quoted = false;
  for (let i = 0; i < text.length; i++) {
    if (quoted && text[i] === "\\") i++;
    else if (text[i] === '"') quoted = !quoted;
    else if (!quoted && text[i] === ":") keys++;
  }
  if (keys !== 1 + 3 * answer.edits.length) return null;
  if (!answer.edits.length) return "empty-edits";
  const spans = new Map();
  let result = "applicable";
  for (const item of answer.edits) {
    if (!item || Object.keys(item).length !== 3) return null;
    const {path, before, after} = item;
    if (![path,before,after].every(v => typeof v === "string" && !v.includes("\0")) ||
        !before || !Object.hasOwn(files,path)) return null;
    const source = files[path], lo = source.indexOf(before), hi = lo + before.length;
    const previous = spans.get(path) || [];
    if (before === after) result = "no-change";
    else if (lo < 0) result = "stale-context";
    else if (source.indexOf(before, lo + 1) >= 0) result = "ambiguous-context";
    else if (previous.some(([a,b]) => lo < b && hi > a)) result = "overlap";
    else spans.set(path,[...previous,[lo,hi]]);
  }
  return result;
}
function inspect(text) {
  const lines = text.trim().split(/\r?\n/);
  if (lines.length >= 3) {
    for (const [name, opening] of Object.entries(envelopes)) {
      if (lines[0] === opening && lines.at(-1) === opening.slice(0,3)) {
        const body = lines.slice(1,-1).join("\n");
        if (diagnose(body) === "applicable") return [name,body];
        return [null,text];
      }
    }
  }
  return [diagnose(text),text];
}
let draft, saved, planned = false;
for (let step = 0; step < nodeCount; step++) {
  const [signal, body] = draft === undefined ? [null,null] : inspect(draft);
  // A malformed or out-of-scope reply cannot trigger more inference.
  // Output it unchanged for rejection by the independent Python validator.
  if (draft !== undefined && signal === null) break;
  switch (pc) {
"""


def synthesize(graph):
    """Generate one closed JS basic block per node directly in runPrintMode."""
    budget = 1 + extra_turns(graph)
    nodes = graph["nodes"]
    statements = [
        f'const budget = {budget}, nodeCount = {len(nodes)}, envelopes = {_compact(FORMATS)};',
        f'let pc = {_compact(graph["entry"])};',
        _ENGINE,
    ]
    for name, node in sorted(nodes.items()):
        op = node["op"]
        code = [f'case {_compact(name)}:']
        if op == "branch":
            field = _compact(node["if"])
            condition = f"traits[{field}]" if node["if"] in TASK else f"signal === {field}"
            code.append(f'pc = {condition} ? {_compact(node["yes"])} : {_compact(node["no"])}; continue;')
        elif op == "emit":
            code.append("break;")
        else:
            if op == "plan":
                code.append('await ask(input[0] + "\\n" + ' + _compact(PROMPTS["plan"]) + '); planned = true;')
            elif op == "propose":
                code.append('draft = await ask(planned ? ' + _compact(PROMPTS["finalize"]) + ' : input[0]);')
            elif op == "critic":
                code.append('await ask(' + _compact(PROMPTS["critic"]) + ');')
            elif op == "replan":
                code.append('draft = await ask(' + _compact(PROMPTS[node.get("strategy", "replan")]) + ');')
            elif op == "save":
                code.append("saved = draft;")
            elif op == "restore":
                code.append("draft = saved;")
            elif op == "unwrap":
                code.append(f'if ({_compact(node["formats"])}.includes(signal)) draft = body;')
            else:
                raise ValueError("unsupported operation")
            code.append(f'pc = {_compact(node["next"])}; continue;')
        statements.append("    " + " ".join(code))
    statements.append(r"""
    default: throw Error("invalid session node");
  }
  break;
}
if (typeof draft !== "string") throw Error("missing Pi proposal");
writeRawStdout(draft + "\n");
""")
    return "\n".join(statements)


def modified(module, graph):
    """Replace only the pinned text-session execution, retaining Pi cleanup."""
    marker = ("await rebindSession()," + START).encode()
    require(hashlib.sha256(module).hexdigest() == BASE
            and module.count(marker) == 1 and module.count(END.encode()) == 1)
    left = module.index(marker)
    right = module.index(END.encode(), left)
    program = synthesize(graph)
    replacement = 'await rebindSession();if(mode==="text"){\n' + program + '\n}else{' + START + '}'
    return module[:left] + replacement.encode() + module[right:]
