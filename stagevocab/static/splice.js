const byId = (id) => document.getElementById(id);
const put = (id, content) => { byId(id).textContent = content; };
const SEG_COLORS = ["#165c50", "#b56615"];

function gapLabel(gap) {
  return "缺失 " + gap.length + " ms · " + gap.start + "–" + gap.end + " ms" + (gap.seam ? " · 接缝" : "");
}

function conflictLabel(item) {
  return "未对齐 · " + item.first.at + " / " + item.second.at + " ms · 姿势差 " + item.distance +
    (item.both_kept ? " · 两帧都保留" : " · 仅保留一帧");
}

function duplicateLabel(item, segments) {
  return "重复 · " + item.kept.at + " ms · 留" + segments[item.kept.segment].role + "原帧 " +
    (item.kept.index + 1) + "，去" + segments[item.dropped.segment].role + "原帧 " + (item.dropped.index + 1);
}

function fillList(container, rows, empty, label, locate, node, button) {
  const CAP = 30;
  const items = rows.slice(0, CAP).map((row) => button(label(row), () => locate(row)));
  if (!rows.length) items.push(node("p", empty));
  if (rows.length > CAP) items.push(node("p", "…共 " + rows.length + " 条"));
  container.replaceChildren(...items);
}

function drawTimeline(canvas, view) {
  const { splice, sources } = view;
  const context = canvas.getContext("2d");
  const width = canvas.width, height = canvas.height;
  const { start, end } = splice.clock;
  const span = Math.max(1, end - start);
  const x = (at) => 42 + (at - start) / span * (width - 84);
  const rows = [30, 58, 106];
  const kept = new Set(splice.frames.map((item) => item.segment + ":" + item.index));
  const conflictAt = new Set();
  for (const item of splice.conflicts)
    for (const position of item.merged) if (position !== null) conflictAt.add(position);
  context.fillStyle = "#ffffff";
  context.fillRect(0, 0, width, height);
  for (const gap of splice.gaps) {
    context.fillStyle = "rgba(209, 67, 43, .15)";
    context.fillRect(x(gap.start), 14, Math.max(2, x(gap.end) - x(gap.start)), height - 42);
    context.fillStyle = "#a12b16";
    context.font = "10px sans-serif";
    context.fillText("缺失 " + gap.length + " ms", Math.min(x(gap.start) + 3, width - 78), 24);
  }
  context.font = "11px sans-serif";
  context.fillStyle = "#192d33";
  ["第一段", "第二段", "拼接后"].forEach((name, row) => context.fillText(name, 4, rows[row] + 4));
  sources.forEach((source, segment) => {
    source.times.forEach((at, index) => {
      context.strokeStyle = kept.has(segment + ":" + index) ? SEG_COLORS[segment] : "#b7c4c0";
      context.beginPath();
      context.moveTo(x(at), rows[segment] - 5);
      context.lineTo(x(at), rows[segment] + 5);
      context.stroke();
    });
  });
  for (const item of splice.conflicts) {
    context.strokeStyle = "#d1432b";
    context.setLineDash([3, 2]);
    context.beginPath();
    context.moveTo(x(item.first.at), rows[0] + 7);
    context.lineTo(x(item.second.at), rows[1] - 7);
    context.stroke();
    context.setLineDash([]);
  }
  splice.frames.forEach((item, position) => {
    context.strokeStyle = conflictAt.has(position) ? "#d1432b" : SEG_COLORS[item.segment];
    context.beginPath();
    context.moveTo(x(item.at), rows[2] - 6);
    context.lineTo(x(item.at), rows[2] + 6);
    context.stroke();
  });
  context.fillStyle = "#455c61";
  context.font = "10px sans-serif";
  context.fillText(start + " ms", x(start) - 8, height - 6);
  context.fillText(end + " ms", Math.min(x(end) - 8, width - 46), height - 6);
}

export function spliceDesk(tools) {
  const { api, run, status, node, button, fill, Player, inspect } = tools;
  const preview = new Player("splice-player", "拼接预览");
  let last = null;

  async function refresh() {
    const { rows } = await api("/classroom/clips");
    const label = (row) =>
      (row.labels?.title ?? "未命名 " + row.id.slice(0, 8)) + " · " + row.frames + " 帧 · " + row.duration + " ms";
    fill("splice-first", rows, label, (row) => row.id);
    fill("splice-second", rows, label, (row) => row.id);
    if (rows.length > 1 && byId("splice-first").value === byId("splice-second").value)
      byId("splice-second").value = rows[1].id;
  }

  function body() {
    const first = byId("splice-first").value;
    const second = byId("splice-second").value;
    if (!first || !second) throw new Error("请先导入或载入两段试片");
    if (first === second) throw new Error("请选择两段不同的源片");
    const window = byId("splice-window").value;
    return {
      first, second,
      window_ms: window === "" ? null : Number(window),
      pose_tolerance: Number(byId("splice-tolerance").value),
      gap_factor: Number(byId("splice-gap").value),
    };
  }

  function render(view) {
    const { splice } = view;
    last = view;
    byId("splice-result").hidden = false;
    drawTimeline(byId("splice-timeline"), view);
    put("splice-summary",
      "拼接后 " + view.merged.frames.length + " 帧 · 去重 " + splice.duplicates.length +
      " 帧 · 姿势冲突 " + splice.conflicts.length + " 处 · 缺失 " + splice.gaps.length +
      " 段（确认后这些接缝信息会一直保留）");
    const gapBefore = new Map(splice.gaps.map((gap) => [gap.before_frame, gap.length]));
    preview.onseek = (index) => {
      const item = splice.frames[index];
      if (!item) return;
      const parts = ["第 " + (index + 1) + " 帧来自" + splice.segments[item.segment].role +
        " · 原帧 " + (item.index + 1)];
      if (gapBefore.has(index)) parts.push("此帧前缺失 " + gapBefore.get(index) + " ms（都没拍到）");
      if (item.also) parts.push("与" + splice.segments[item.also.segment].role + "原帧 " + (item.also.index + 1) + " 重复");
      put("splice-frame-info", parts.join(" · "));
    };
    preview.load(view.merged);
    fillList(byId("splice-gaps"), splice.gaps, "没有缺失段", gapLabel,
      (gap) => preview.seek(gap.before_frame), node, button);
    fillList(byId("splice-conflicts"), splice.conflicts, "没有姿势冲突", conflictLabel,
      (item) => preview.seek(item.merged.find((position) => position !== null)), node, button);
    fillList(byId("splice-duplicates"), splice.duplicates, "没有重复帧",
      (item) => duplicateLabel(item, splice.segments),
      (item) => preview.seek(item.frame), node, button);
  }

  byId("splice-open").onclick = () => run(async () => {
    const view = await api("/splices/preview", body());
    render(view);
    status("接续预览已生成，请核对缺失段与冲突");
  });
  byId("splice-confirm").onclick = () => run(async () => {
    if (!last) return;
    const result = await api("/splices", body());
    await refresh();
    await inspect(result.id, "拼接试片", "由两段原件接缝拼接而成；接缝信息见「拼接溯源」。");
    status("拼接已确认，可在上方查词并确认词义");
  });
  byId("splice-refresh").onclick = () => run(async () => {
    await refresh();
    status("源片列表已刷新");
  });
  for (const id of ["splice-first", "splice-second", "splice-window", "splice-tolerance", "splice-gap"])
    byId(id).addEventListener("change", () => { byId("splice-result").hidden = true; last = null; });
  return { refresh, preview };
}

export function showProvenance(record, desk) {
  const { source, origin, api, run, node, button } = desk;
  const panel = byId("splice-origin");
  source.onseek = null;
  if (!record) {
    panel.hidden = true;
    return;
  }
  panel.hidden = false;
  const longest = record.gaps.reduce((max, gap) => Math.max(max, gap.length), 0);
  put("origin-summary",
    "由 " + record.segments.length + " 段原件拼成 · 去重 " + record.duplicates.length +
    " 帧 · 姿势冲突 " + record.conflicts.length + " 处 · 缺失 " + record.gaps.length +
    " 段" + (longest ? "（最长 " + longest + " ms）" : "") +
    (record.created ? " · 确认于 " + record.created : ""));
  byId("origin-segments").replaceChildren(...record.segments.map((segment) =>
    button(segment.role + " · " + segment.id.slice(0, 12) + "… · " + segment.frames + " 帧",
      () => run(async () => {
        origin.load(await api("/media/" + segment.id));
        put("origin-frame-info", "正在查看" + segment.role + "原件 · 共 " + segment.frames + " 帧");
      }))));
  fillList(byId("origin-gaps"), record.gaps, "没有缺失段", gapLabel,
    (gap) => source.seek(gap.before_frame), node, button);
  fillList(byId("origin-conflicts"), record.conflicts, "没有姿势冲突", conflictLabel,
    (item) => source.seek(item.merged.find((position) => position !== null)), node, button);
  const gapBefore = new Map(record.gaps.map((gap) => [gap.before_frame, gap.length]));
  let current = null;
  source.onseek = (index) => {
    current = record.frames[index] ?? null;
    if (!current) return;
    const segment = record.segments[current.segment];
    const parts = ["当前帧来自" + segment.role + " · 原帧 " + (current.index + 1) + " · " + current.at + " ms"];
    if (gapBefore.has(index)) parts.push("此帧前缺失 " + gapBefore.get(index) + " ms（都没拍到）");
    if (current.also)
      parts.push("与" + record.segments[current.also.segment].role + "原帧 " + (current.also.index + 1) + " 重复，已去重");
    put("origin-frame-info", parts.join(" · "));
  };
  source.onseek(source.index ?? 0);
  byId("origin-locate").onclick = () => run(async () => {
    if (!current) return;
    const segment = record.segments[current.segment];
    origin.load(await api("/media/" + segment.id));
    origin.seek(current.index);
    put("origin-frame-info", "已定位到" + segment.role + "原帧 " + (current.index + 1) + " · " + current.at + " ms");
  });
}
