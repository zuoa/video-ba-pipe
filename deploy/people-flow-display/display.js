'use strict';

const api = '/api/people-flow/display';
const refreshMs = 5000;
const snapshotLimit = 6;
const numbers = new Intl.NumberFormat('zh-CN');
const times = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai',
  hour: '2-digit',
  minute: '2-digit',
  second: '2-digit',
  hourCycle: 'h23',
});

const statusText = document.getElementById('status');
const updated = document.getElementById('updated');
const updatedTime = document.getElementById('updated-time');
const inCount = document.getElementById('in-count');
const outCount = document.getElementById('out-count');
const wall = document.getElementById('snapshots');
const template = document.getElementById('snapshot-template');
const empty = document.getElementById('empty');
const visibleCards = new Map();
const emptyCards = Array.from({ length: snapshotLimit }, () => {
  const card = document.createElement('div');
  card.className = 'snapshot empty';
  card.setAttribute('aria-hidden', 'true');
  return card;
});

let reportDate;

function setTime(element, timestamp) {
  const date = new Date(timestamp * 1000);
  element.dateTime = date.toISOString();
  element.textContent = times.format(date);
}

function loadSnapshot(photo, url) {
  const placeholder = photo.querySelector('span');
  const image = document.createElement('img');
  image.alt = '过线抓拍';
  image.hidden = true;
  image.addEventListener('load', () => {
    placeholder.hidden = true;
    image.hidden = false;
  }, { once: true });
  image.addEventListener('error', () => {
    image.remove();
    placeholder.hidden = false;
  }, { once: true });
  image.src = url;
  photo.append(image);
}

function renderSnapshots(snapshots) {
  const ids = new Set(snapshots.map(({ id }) => id));
  for (const [id, card] of visibleCards) {
    if (!ids.has(id)) {
      card.remove();
      visibleCards.delete(id);
    }
  }
  const cards = snapshots.map((snapshot) => {
    let card = visibleCards.get(snapshot.id);
    if (!card) {
      card = template.content.firstElementChild.cloneNode(true);
      card.classList.add(`direction-${snapshot.direction}`);
      card.querySelector('.direction').textContent = snapshot.direction === 'in' ? '↘ 进入' : '↗ 离开';
      setTime(card.querySelector('time'), snapshot.occurred_at);
      visibleCards.set(snapshot.id, card);
    }

    const photo = card.querySelector('.photo');
    if (!photo.querySelector('img')) loadSnapshot(photo, snapshot.image_url);
    return card;
  });

  const slots = cards.concat(emptyCards.slice(0, snapshotLimit - cards.length));
  slots.forEach((card, index) => {
    if (wall.children[index] !== card) wall.insertBefore(card, wall.children[index] || null);
  });
  while (wall.children.length > snapshotLimit) wall.lastElementChild.remove();
  empty.hidden = !reportDate || snapshots.length > 0;
}

function setStatus(state, text) {
  statusText.dataset.state = state;
  if (statusText.textContent !== text) statusText.textContent = text;
}

function clearReport() {
  reportDate = undefined;
  updated.hidden = true;
  inCount.textContent = '—';
  outCount.textContent = '—';
  renderSnapshots([]);
}

async function refresh() {
  const controller = new AbortController();
  const deadline = setTimeout(() => controller.abort(), 4500);
  try {
    const response = await fetch(`${api}/summary`, { cache: 'no-store', signal: controller.signal });
    if (response.status === 403) {
      clearReport();
      setStatus('waiting', '客流大屏已关闭');
      return;
    }
    if ([401, 404, 409].includes(response.status)) {
      clearReport();
      setStatus('error', response.status === 409 ? '请检查大屏区域配置' : '请检查大屏授权');
      return;
    }
    if (!response.ok) throw new Error(`HTTP ${response.status}`);

    const data = await response.json();
    reportDate = data.date;
    inCount.textContent = numbers.format(data.in_count);
    outCount.textContent = numbers.format(data.out_count);
    setTime(updatedTime, data.updated_at);
    updatedTime.textContent = `${reportDate} ${updatedTime.textContent}`;
    updated.hidden = false;
    renderSnapshots(data.snapshots);
    setStatus('live', '实时更新');
  } catch {
    setStatus('offline', reportDate ? '连接中断 · 显示上次数据' : '正在重连');
  } finally {
    clearTimeout(deadline);
    setTimeout(refresh, refreshMs);
  }
}

clearReport();
refresh();
