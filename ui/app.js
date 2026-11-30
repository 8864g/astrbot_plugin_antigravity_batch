"use strict";
const byId = (id) => document.getElementById(id);
const labels = {
  queued: "排队中", running: "制作中", ready: "待发送", sending: "发送中",
  sent: "已发送", timeout: "制作超时", uncertain: "待核对", failed: "失败",
};
const formatter = new Intl.DateTimeFormat("zh-CN", {
  timeZone: "Asia/Shanghai", dateStyle: "short", timeStyle: "medium",
});
let token = "";
let paused = false;

function notify(message, isError = false) {
  byId("notice").textContent = message;
  byId("notice").classList.toggle("failure", isError);
}
async function api(path, data) {
  const headers = {Authorization: "Bearer " + token};
  if (data) headers["Content-Type"] = "application/json";
  const response = await fetch(path, {
    headers, method: data ? "POST" : "GET", body: data ? JSON.stringify(data) : undefined,
    cache: "no-store",
  });
  if (!response.ok) {
    if (response.status === 401) throw new Error("密钥无效，请重新连接。");
    if (response.status === 500) throw new Error("服务暂时无法处理请求。");
    throw new Error((await response.text()).trim() || "请求失败。");
  }
  return response.json();
}
function cell(row, text, label) {
  const item = row.insertCell();
  item.textContent = text;
  item.dataset.label = label;
  return item;
}
function reportAction(label, callback) {
  const button = document.createElement("button");
  button.type = "button";
  button.className = "secondary tiny";
  button.textContent = label;
  button.addEventListener("click", async () => {
    button.disabled = true;
    try { await callback(); } catch (error) { notify(error.message, true); }
    finally { button.disabled = false; }
  });
  return button;
}
async function download(job) {
  const response = await fetch("/admin/jobs/" + job.id + "/download", {
    headers: {Authorization: "Bearer " + token}, cache: "no-store",
  });
  if (!response.ok) throw new Error("报告暂时无法下载。");
  const link = document.createElement("a");
  link.href = URL.createObjectURL(await response.blob());
  link.download = job.filename;
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);
}
function render(data) {
  paused = data.paused;
  byId("dashboard").hidden = false;
  byId("connect").hidden = true;
  byId("disconnect").hidden = false;
  byId("mode").textContent = paused ? "已暂停" : data.worker_online ? "反重力已连接" : "等待反重力连接";
  byId("mode").classList.toggle("warning", paused || !data.worker_online);
  byId("pause").textContent = paused ? "恢复调度" : "暂停调度";
  const list = byId("groups");
  const target = byId("target");
  const previous = target.value;
  list.replaceChildren();
  target.replaceChildren();
  for (const group of data.groups) {
    const item = document.createElement("li");
    item.textContent = group.id;
    const detail = document.createElement("span");
    detail.textContent = group.platform + " · " + group.period + " 分钟一批 · " + group.pending + " 条待处理";
    item.append(detail);
    list.append(item);
    target.add(new Option(String(group.id), String(group.id)));
  }
  if (previous && [...target.options].some((option) => option.value === previous)) target.value = previous;
  byId("enqueue").disabled = data.groups.length === 0;
  if (!data.groups.length) {
    const item = document.createElement("li");
    item.textContent = "请在 AstrBot 插件设置中添加目标群。";
    list.append(item);
  }
  const jobs = byId("jobs");
  jobs.replaceChildren();
  for (const job of data.jobs) {
    const row = jobs.insertRow();
    cell(row, job.id, "批次");
    cell(row, job.group_id, "群号");
    cell(row, job.kind === "history" ? "群聊纪要" : "批量问答", "任务");
    cell(row, job.item_count, "条数");
    const status = cell(row, "", "状态");
    const badge = document.createElement("span");
    badge.className = "pill" + (["timeout", "uncertain", "failed"].includes(job.state) ? " warning" : "");
    badge.textContent = labels[job.state] || job.state;
    status.append(badge);
    if (job.reason) {
      const note = document.createElement("span");
      note.className = "note";
      note.textContent = job.reason;
      status.append(note);
    }
    cell(row, formatter.format(job.updated * 1000), "更新");
    const operations = cell(row, "", "报告");
    operations.className = "operations";
    if (job.filename) operations.append(reportAction("下载", () => download(job)));
    if (job.filename && job.state === "uncertain") {
      operations.append(reportAction("核对投递", async () => {
        const info = await api("/admin/jobs/" + job.id + "/confirm", {});
        notify(info.found ? "已在群文件中确认报告。" : "暂未在群文件中找到此报告。");
        await refresh();
      }));
    }
  }
  byId("empty").hidden = Boolean(data.jobs.length);
}
async function refresh() {
  const session = token;
  const data = await api("/admin/status");
  if (session && session === token) render(data);
}
byId("connect").addEventListener("submit", async (event) => {
  event.preventDefault();
  token = byId("key").value;
  byId("key").value = "";
  try { await refresh(); notify(""); }
  catch (error) { token = ""; notify(error.message, true); }
});
byId("disconnect").addEventListener("click", () => {
  token = "";
  byId("mode").textContent = "待连接";
  byId("mode").classList.remove("warning");
  byId("connect").hidden = false;
  byId("disconnect").hidden = true;
  byId("dashboard").hidden = true;
  byId("groups").replaceChildren();
  byId("jobs").replaceChildren();
  byId("target").replaceChildren();
  notify("");
  byId("key").focus();
});
byId("pause").addEventListener("click", async () => {
  byId("pause").disabled = true;
  try { await api("/admin/pause", {paused: !paused}); await refresh(); }
  catch (error) { notify(error.message, true); }
  finally { byId("pause").disabled = false; }
});
byId("refresh").addEventListener("click", async () => {
  try { await refresh(); }
  catch (error) { notify(error.message, true); }
});
byId("history").addEventListener("submit", async (event) => {
  event.preventDefault();
  byId("enqueue").disabled = true;
  notify("正在读取指定时段的群消息…");
  try {
    const reply = await api("/admin/history", {
      group: byId("target").value, start: byId("start").value, end: byId("end").value,
    });
    notify(reply.id ? (reply.inserted ? "已提交批次 " : "这个时间段已有批次 ") + reply.id : "该时间段没有可整理的群消息。");
    await refresh();
  } catch (error) { notify(error.message, true); }
  finally { byId("enqueue").disabled = !byId("target").options.length; }
});
setInterval(() => {
  if (token && !document.hidden) refresh().catch((error) => notify(error.message, true));
}, 10000);
