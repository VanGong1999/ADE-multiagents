// Synthetic documents only. Keep the readings immutable and decisions in memory.
const $ = selector => document.querySelector(selector);
let en = !(new URLSearchParams(location.search).get("lang") || navigator.language).startsWith("zh");
const tr = (zh, english) => en ? english : zh;
const answers = samples.map(() => null);
let index = 0, cell = 0, zoom = false;

function button(parent, label, pressed, click) {
  const node = document.createElement("button");
  node.textContent = label;
  node.setAttribute("aria-pressed", pressed);
  node.onclick = click;
  $(parent).append(node);
  return node;
}

function locate(i) {
  const sample = samples[index];
  cell = i;
  const box = [sample.target, ...sample.related][i].box;
  const [x, y, right, bottom] = box;
  const rect = $("#focus");
  const color = cell ? "#008678" : "#db7600";
  for (const [key, value] of Object.entries({x, y, width:right-x, height:bottom-y, stroke:color, fill:color})) {
    rect.setAttribute(key, value);
  }
  $("svg").setAttribute("viewBox", zoom ? [x-100, y-70, right-x+200, bottom-y+140].join(" ") : "96 195 1420 735");
  $("#zoom").textContent = zoom ? tr("查看表格","Show table") : tr("放大选中格","Zoom in");
  Array.from($(".chips").children).forEach((node,j) => node.setAttribute("aria-pressed", i === j));
  $("svg").setAttribute("aria-label", $(".chips").children[i].textContent);
}

function feedback() {
  const answer = answers[index], sample = samples[index];
  const count = answers.filter(a => a !== null).length;
  $("#progress").textContent = tr("已处理 ","Reviewed ") + count + " / " + samples.length;
  Array.from($("#choices").children).forEach((node,i) => node.setAttribute("aria-pressed", i === answer));
  $("#feedback").textContent = answer === null
    ? tr("点击候选读数，对照制表时的原值。看不清可以留空。","Choose a reading to compare with the source value. You can leave it unresolved.")
    : answer === 2 ? tr("已留待复核。导出值为空，两路读数均保留。","Held for review. Both readings are kept and the value stays null.")
    : (sample.readings[answer] === sample.reference ? tr("与原值一致。","Match. ") : tr("有出入，可重新选择。","Mismatch. Try again. "))
      + tr("制表原值为 ","Source value is ") + sample.reference;
  $("#next").disabled = answer === null;
  $("#next").textContent = count === samples.length ? tr("导出三份核对记录 ↓","Download all reviews ↓") : tr("下一份 →","Next sample →");
}

function show(i) {
  index = i;
  const s = samples[i];
  document.documentElement.lang = en ? "en" : "zh";
  $("#lang").textContent = tr("English","中文");
  $("#tag").textContent = tr("离线体验　/　双引擎交叉核对","OFFLINE DEMO　/　OCR CROSS-CHECK");
  $("h1").textContent = tr(["这格是数字 9，还是单位 g？","重量单位是千克，还是干克？","表头少了一个字，影响几行？"],
    ["Is that a 9 or a g?", "Does the unit say 千克 or 干克?", "How many rows depend on this header?"])[i];
  $("#hint").textContent = tr("两路 OCR 读出了相同的数字。核对高亮的"+(i===2?"表头":"单位")+"，再判断这些数字的含义。",
    "Both engines agree on the numbers. Check the highlighted "+(i===2?"header":"unit")+" before using them.");
  $("nav").replaceChildren();
  tr(["库存清单","物资明细","检测结果"],["Inventory","Supplies","Lab results"]).forEach((name,j) =>
    button("nav","0"+(j+1)+"　"+name, i===j, () => {zoom=false; show(j); $("nav").children[j].focus();}));
  $("#source").textContent = tr("原页证据","Source evidence");
  $("#full").textContent = tr("完整原图 ↗","Full image ↗");
  $("#full").href = s.name+".png";
  $("#scan").setAttribute("href", s.name+".png");
  $("#scan").setAttribute("width",s.width);
  $("#scan").setAttribute("height",s.height);
  $("#relation").textContent = tr("点击定位争议格和受影响的数字","Locate the disputed cell and affected numbers");
  $(".chips").replaceChildren();
  [s.target,...s.related].forEach((c,j) => button(".chips",
    (j ? c.text : tr("争议格","Dispute"))+" · R"+c.row+"C"+c.col, cell===j, () => locate(j)));
  locate(0);
  $("#question").textContent = tr("你在争议格里看到了什么？","What does the disputed cell say?");
  $("#choices").replaceChildren();
  [...s.engines,tr("看不清，留待复核","Unsure · hold for review")].forEach((name,j) => {
    const option = button("#choices", name, false, () => {answers[i]=j; locate(0); feedback();});
    if (j < 2) {
      const value = document.createElement("b");
      value.textContent = s.readings[j];
      option.prepend(value);
    }
  });
  $("#note").textContent = tr("合成样本 · 真实 OCR 预计算结果 · 选择仅在本页保留，刷新后清空","Synthetic examples · Recorded OCR outputs · Refresh clears choices");
  $("#save").textContent = tr("下载当前记录 JSON ↓","Save JSON ↓");
  feedback();
}

function save() {
  const reviews = samples.map((s,i) => ({...s, status:["selected","selected","held"][answers[i]] || "unseen",
    value:s.readings[answers[i]] ?? null, engine:s.engines[answers[i]] ?? null}));
  const link = document.createElement("a");
  link.href = URL.createObjectURL(new Blob([JSON.stringify({synthetic:true,reviews},null,2)], {type:"application/json"}));
  link.download = "omniocr-demo.json";
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);
}

$("#save").onclick = save;
$("#next").onclick = () => {
  const next = answers.findIndex(a => a === null);
  if (next < 0) return save();
  zoom = false;
  show(next);
  $("#choices").firstChild.focus();
};
$("#zoom").onclick = () => {zoom=!zoom; locate(cell);};
$("#lang").onclick = () => {en=!en; show(index);};
show(0);
