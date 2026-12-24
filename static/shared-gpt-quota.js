// Reusable on same-origin services. Calls are independent of the model selector.
(() => {
  if (customElements.get('minslab-gpt-quota')) return;
  const integer = new Intl.NumberFormat('ko-KR');
  const dollars = new Intl.NumberFormat('en-US', {style:'currency', currency:'USD'});
  const kst = new Intl.DateTimeFormat('sv-SE', {
    timeZone:'Asia/Seoul', month:'2-digit', day:'2-digit',
    hour:'2-digit', minute:'2-digit', hourCycle:'h23'
  });
  function formatReset(iso) {
    const parts = Object.fromEntries(kst.formatToParts(new Date(iso)).map(p => [p.type,p.value]));
    return parts.month + '/' + parts.day + ' ' + parts.hour + ':' + parts.minute;
  }
  function column(item) {
    const cell = document.createElement('div');
    cell.dataset.group = item.group;
    const label = document.createElement('span');
    label.textContent = item.label + ' 잔여';
    const amount = document.createElement('strong');
    const date = document.createElement('small');
    const credit = item.unit === 'USD';
    if (Number.isFinite(item.remaining) && item.resets_at) {
      amount.textContent = credit
        ? (item.remaining > 0 && item.remaining < .01 ? '< $0.01' : dollars.format(item.remaining))
        : integer.format(item.remaining) + ' 토큰';
      date.textContent = formatReset(item.resets_at) + ' 리셋';
      cell.title = item.label + ' · 공용 ' + (credit ? '월 크레딧' : '일일 토큰') +
        ' 잔여량 ' + amount.textContent + ' · ' + date.textContent + ' (한국시간)';
      if (!item.remaining) cell.className = 'depleted';
    } else {
      amount.textContent = '확인 불가';
      date.textContent = '리셋 미확인';
    }
    cell.append(label,amount,date);
    return cell;
  }
  class SharedQuota extends HTMLElement {
    connectedCallback() {
      this.setAttribute('role','group');
      this.setAttribute('aria-label','공용 GPT 잔여량 및 리셋 시각 (한국시간)');
      this.onFocus = () => this.refresh();
      window.addEventListener('focus',this.onFocus);
      document.addEventListener('visibilitychange',this.onFocus);
      this.refresh();
    }
    disconnectedCallback() {
      clearTimeout(this.timer);
      this.controller?.abort();
      window.removeEventListener('focus',this.onFocus);
      document.removeEventListener('visibilitychange',this.onFocus);
    }
    async refresh() {
      clearTimeout(this.timer);
      if (!this.isConnected || document.hidden || !this.getClientRects().length) return;
      this.controller?.abort();
      const controller = this.controller = new AbortController();
      const timeout = setTimeout(() => controller.abort(), 10000);
      let delay = 60000;
      try {
        const response = await fetch('/api/shared/gpt/quotas',{signal:controller.signal,cache:'no-store'});
        if (!response.ok) throw Error();
        const {items,checked_at} = await response.json();
        if (controller !== this.controller || !this.isConnected) return;
        if (items?.length !== 3) throw Error();
        this.replaceChildren(...items.map(column));
        for (const item of items) {
          if (item.resets_at) {
            const next = Date.parse(item.resets_at) - Date.parse(checked_at);
            delay = Math.min(delay, Math.max(1000, next + 500));
          }
        }
      } catch {
        if (controller !== this.controller || !this.isConnected) return;
        const retry = document.createElement('button');
        retry.type = 'button';
        retry.textContent = '공용 잔여량 다시 조회 ↻';
        retry.onclick = () => this.refresh();
        this.replaceChildren(retry);
        delay = 15000;
      } finally {
        clearTimeout(timeout);
        if (controller === this.controller && this.isConnected)
          this.timer = setTimeout(() => this.refresh(),delay);
      }
    }
  }
  customElements.define('minslab-gpt-quota',SharedQuota);
})();
