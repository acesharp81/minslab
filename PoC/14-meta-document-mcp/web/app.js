"use strict";
const el = id => document.getElementById(id);
const sample = {
  title: "달빛도서관 운영 안내",
  summary: "12월부터 매주 수요일에 밤 9시까지 운영합니다.",
  keywords: ["달빛도서관", "수요일", "연장 운영"]
};
let selected;
let copyTimer;

function show(output) {
  el("input").setAttribute("aria-pressed", String(!output));
  el("output").setAttribute("aria-pressed", String(output));
  const request = {name: "analyze_sample", arguments: {model: selected}};
  el("code").textContent = JSON.stringify(output ? sample : request, null, 2);
  el("copy").textContent = "복사";
  el("copy").disabled = !selected;
}

function addCard(item) {
  const card = el("card").content.cloneNode(true);
  const radio = card.querySelector("input");
  radio.value = item.id;
  radio.checked = selected === item.id;
  radio.addEventListener("change", () => {
    selected = item.id;
    show(false);
  });
  card.querySelector("strong").textContent = item.label;
  const money = item.monthly;
  const format = n => money ? "$" + n.toFixed(2) : n.toLocaleString("ko-KR");
  const meter = card.querySelector("progress");
  const amount = card.querySelector(".amount");
  if (item.remaining === null) {
    amount.textContent = "잔여량 확인 불가";
    meter.hidden = true;
  } else {
    amount.textContent = format(item.remaining) + " / " + format(item.limit) + (money ? "" : " 토큰");
    meter.value = 100 * item.remaining / item.limit;
  }
  card.querySelector(".period").textContent = money
    ? "월 크레딧 · 매월 1일 00시 갱신"
    : "일일 토큰 · 매일 09시 갱신";
  el("models").append(card);
}

async function init() {
  try {
    const response = await fetch("./api/models");
    if (!response.ok) throw new Error();
    const data = await response.json();
    selected = data.default;
    data.models.forEach(addCard);
    const online = data.models.every(m => m.remaining !== null);
    el("status").textContent = online ? "공용 원장 연결됨" : "공용 한도 확인 필요";
    el("status").classList.toggle("online", online);
    show(false);
  } catch {
    el("status").textContent = "조회 실패";
    el("models").textContent = "모델 정보를 불러오지 못했습니다. 페이지를 새로고침하세요.";
  }
}

el("input").onclick = () => show(false);
el("output").onclick = () => show(true);
el("copy").onclick = async () => {
  try {
    await navigator.clipboard.writeText(el("code").textContent);
    el("copy").textContent = "복사됨";
  } catch {
    const range = document.createRange();
    range.selectNodeContents(el("code"));
    window.getSelection().removeAllRanges();
    window.getSelection().addRange(range);
    el("copy").textContent = "직접 복사";
  }
  clearTimeout(copyTimer);
  copyTimer = setTimeout(() => { el("copy").textContent = "복사"; }, 2000);
};
init();
