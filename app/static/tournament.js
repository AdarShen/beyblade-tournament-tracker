function handleScoreGridKey(e, input) {
    if (e.key !== 'Enter' && e.key !== 'ArrowDown' && e.key !== 'ArrowUp') return;
    e.preventDefault();
    const curRow = parseInt(input.dataset.rowIdx, 10);
    const colKey = input.dataset.colKey;
    const step = (e.key === 'ArrowUp' || (e.key === 'Enter' && e.shiftKey)) ? -1 : 1;
    const target = document.querySelector(`input[data-score-input][data-col-key="${colKey}"][data-row-idx="${curRow + step}"]`);
    if (target) {
        target.focus();
        target.select();
    }
}

function toggleTournamentEdit() {
    const panel = document.getElementById('tournament-edit-panel');
    if (panel) panel.classList.toggle('hidden');
}

function openRoundEditModal(btn) {
    const modal = document.getElementById('bx-round-edit-modal');
    const form = document.getElementById('bx-round-edit-form');
    const labelInput = document.getElementById('bx-round-edit-label');
    const oppInput = document.getElementById('bx-round-edit-opponent');
    if (!modal || !form) return;
    form.action = `/tournaments/${window.BX_TOURNAMENT_ID}/rounds/${btn.dataset.roundId}/edit`;
    labelInput.value = btn.dataset.roundLabel || '';
    oppInput.value = btn.dataset.roundOpponent || '';
    modal.classList.remove('hidden');
    modal.classList.add('flex');
    labelInput.focus();
    labelInput.select();
}

function closeRoundEditModal() {
    const modal = document.getElementById('bx-round-edit-modal');
    if (!modal) return;
    modal.classList.add('hidden');
    modal.classList.remove('flex');
}
document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') closeRoundEditModal();
});

// Gerçek Finish Tipi Giriş Paneli (+1 Spin / +2 Over / +2 Burst / +3 Xtreme)
let quickScoreInput = null;
let manualKeyboardMode = false;

function onScoreCellActivate(input) {
    if (window.innerWidth < 640 && !manualKeyboardMode) {
        input.readOnly = true;
        openQuickScoreBar(input);
    }
}

function onScoreCellFocus(input) {
    if (window.innerWidth >= 640 || manualKeyboardMode) {
        input.readOnly = false;
        input.select();
        openQuickScoreBar(input);
    }
}

function enableManualKeyboard() {
    if (!quickScoreInput) return;
    manualKeyboardMode = true;
    quickScoreInput.readOnly = false;
    quickScoreInput.focus();
    quickScoreInput.select();
    setTimeout(() => { manualKeyboardMode = false; }, 1000);
}

function syncQuickScorePadUI() {
    if (!quickScoreInput) return;
    const side = quickScoreInput.dataset.side || 'taken';
    const badge = document.getElementById('qs-side-badge');
    const ctx = document.getElementById('qs-context');
    if (badge) {
        badge.textContent = side === 'taken' ? 'ALINAN' : 'VERİLEN';
        badge.className = 'px-1.5 py-0.5 rounded-[2px] text-[10px] font-bold uppercase shrink-0 ' + (
            side === 'taken' ? 'bg-th-win text-white' : 'bg-th-loss text-white'
        );
    }
    if (ctx) {
        ctx.textContent = `${quickScoreInput.dataset.comboName} · ${quickScoreInput.dataset.roundLabel}`;
    }
    for (const ft of ['spin', 'over', 'burst', 'xtreme']) {
        const cnt = parseInt(quickScoreInput.dataset[`fin${ft.charAt(0).toUpperCase() + ft.slice(1)}`], 10) || 0;
        const cntEl = document.getElementById(`qs-cnt-${ft}`);
        const decBtn = document.getElementById(`qs-dec-${ft}`);
        if (cntEl) cntEl.textContent = String(cnt);
        if (decBtn) {
            decBtn.disabled = cnt <= 0;
            decBtn.style.opacity = cnt <= 0 ? '0.35' : '1';
        }
    }
}

function renderCellFinishMini(roundId, comboId, side, finishes) {
    const el = document.getElementById(`fin-mini-${roundId}-${comboId}-${side}`);
    if (!el) return;
    const parts = [];
    if (finishes.xtreme) parts.push(`<span style="color:var(--fin-xtreme)">${finishes.xtreme}X</span>`);
    if (finishes.burst) parts.push(`<span style="color:var(--fin-burst)">${finishes.burst}B</span>`);
    if (finishes.over) parts.push(`<span style="color:var(--fin-over)">${finishes.over}O</span>`);
    if (finishes.spin) parts.push(`<span style="color:var(--fin-spin)">${finishes.spin}S</span>`);
    el.innerHTML = parts.join(' ');
}

function openQuickScoreBar(input) {
    if (quickScoreInput && quickScoreInput !== input) {
        quickScoreInput.classList.remove('ring-1', 'ring-th-accent');
    }
    quickScoreInput = input;
    quickScoreInput.classList.add('ring-1', 'ring-th-accent');
    const bar = document.getElementById('bx-quick-score');
    if (!bar) return;
    bar.classList.remove('hidden');
    bar.classList.add('flex');
    syncQuickScorePadUI();
    positionQuickScoreBar();
}

function positionQuickScoreBar() {
    const bar = document.getElementById('bx-quick-score');
    if (!bar || !quickScoreInput || bar.classList.contains('hidden')) return;
    if (window.innerWidth < 640) {
        bar.style.left = '';
        bar.style.top = '';
        return;
    }
    const rect = quickScoreInput.getBoundingClientRect();
    const barW = bar.offsetWidth || 372;
    const barH = bar.offsetHeight || 135;
    const left = Math.min(Math.max(8, rect.left + rect.width / 2 - barW / 2), window.innerWidth - barW - 8);
    let top = rect.bottom + 6;
    if (top + barH > window.innerHeight - 12) {
        top = Math.max(56, rect.top - barH - 6);
    }
    bar.style.left = `${left}px`;
    bar.style.top = `${top}px`;
}

function closeQuickScoreBar() {
    if (quickScoreInput) {
        quickScoreInput.classList.remove('ring-1', 'ring-th-accent');
        quickScoreInput.readOnly = false;
    }
    const bar = document.getElementById('bx-quick-score');
    if (bar) {
        bar.classList.add('hidden');
        bar.classList.remove('flex');
    }
    quickScoreInput = null;
}

async function applyFinish(finishType, delta) {
    if (!quickScoreInput) return;
    const input = quickScoreInput;
    const fd = new FormData();
    fd.append('round_id', input.dataset.roundId);
    fd.append('combo_id', input.dataset.comboId);
    fd.append('side', input.dataset.side);
    fd.append('finish_type', finishType);
    fd.append('delta', String(delta));

    if (window.showBxToast) showBxToast('Kaydediliyor...', 'loading');
    try {
        const resp = await fetch(`/tournaments/${window.BX_TOURNAMENT_ID}/scores/finish`, {
            method: 'POST',
            body: fd,
        });
        if (!resp.ok) throw new Error('HTTP ' + resp.status);
        const data = await resp.json();

        input.value = String(data.value);
        syncScoreHeat(input);
        input.dataset.finSpin = String(data.finishes.spin);
        input.dataset.finOver = String(data.finishes.over);
        input.dataset.finBurst = String(data.finishes.burst);
        input.dataset.finXtreme = String(data.finishes.xtreme);
        renderCellFinishMini(data.round_id, data.combo_id, data.side, data.finishes);
        syncQuickScorePadUI();

        input.classList.remove('bx-saved-flash');
        void input.offsetWidth;
        input.classList.add('bx-saved-flash');

        const t = data.totals;
        const setTxt = (id, v) => { const el = document.getElementById(id); if (el) el.textContent = String(v); };
        const setHtml = (id, h) => { const el = document.getElementById(id); if (el) el.innerHTML = h; };
        setTxt(`combo-${data.combo_id}-taken`, t.c_taken);
        setTxt(`combo-${data.combo_id}-given`, t.c_given);
        setHtml(`combo-${data.combo_id}-diff`, t.c_diff_html);
        setTxt(`round-${data.round_id}-taken`, t.r_taken);
        setTxt(`round-${data.round_id}-given`, t.r_given);
        setTxt('grand-taken', t.g_taken);
        setTxt('grand-given', t.g_given);
        setHtml('grand-diff', t.g_diff_html);
        setHtml('kpi-grand-diff', t.g_diff_html);
        setTxt('kpi-grand-tg', `(${t.g_taken} / ${t.g_given})`);
        if (t.mvp_name !== null) {
            setTxt('kpi-mvp-name', t.mvp_name);
            setHtml('kpi-mvp-diff', t.mvp_diff_html);
        }
        if (window.showBxToast) showBxToast('Kaydedildi', 'ok');
    } catch (_err) {
        if (window.showBxToast) showBxToast('Kayıt hatası — tekrar dene', 'error');
    }
}

document.addEventListener('click', (e) => {
    const bar = document.getElementById('bx-quick-score');
    if (!bar || bar.classList.contains('hidden')) return;
    if (bar.contains(e.target) || e.target.closest('input[data-score-input]')) return;
    closeQuickScoreBar();
});
document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') closeQuickScoreBar();
});
window.addEventListener('scroll', positionQuickScoreBar, true);
window.addEventListener('resize', positionQuickScoreBar);

// Paylaşım Özeti Kopyalama & PNG Kart İndirme
function getLiveShareData() {
    const wlText = document.getElementById('wl-record')?.textContent?.trim() || `${SHARE_DATA.wins}G - ${SHARE_DATA.losses}M`;
    const gTaken = parseInt(document.getElementById('grand-taken')?.textContent || SHARE_DATA.taken, 10) || 0;
    const gGiven = parseInt(document.getElementById('grand-given')?.textContent || SHARE_DATA.given, 10) || 0;
    const combos = SHARE_DATA.combos.map((c) => {
        const tk = parseInt(document.getElementById(`combo-${c.id}-taken`)?.textContent, 10);
        const gv = parseInt(document.getElementById(`combo-${c.id}-given`)?.textContent, 10);
        const taken = Number.isNaN(tk) ? c.taken : tk;
        const given = Number.isNaN(gv) ? c.given : gv;
        return { ...c, taken, given, diff: taken - given };
    });
    return { ...SHARE_DATA, wlText, taken: gTaken, given: gGiven, diff: gTaken - gGiven, combos };
}

function copyTournamentSummary() {
    const d = getLiveShareData();
    const diffStr = d.diff > 0 ? `+${d.diff}` : `${d.diff}`;
    const header = `🏆 ${d.name} (${d.date} · ${d.format})${d.placement ? ` — ${d.placement}` : ''}`;
    const stats = `Skor: ${d.wlText} | Puan: ${d.taken}/${d.given} (Net ${diffStr})`;
    const deckLines = d.combos.map((c, i) => {
        const cDiff = c.diff > 0 ? `+${c.diff}` : `${c.diff}`;
        const w = c.weight !== null ? ` · ${c.weight.toFixed(2)}g` : '';
        return `${i + 1}. ${c.name}${w} [${c.taken}/${c.given}, ${cDiff}]`;
    });
    const text = [header, stats, '', ...deckLines].join('\n');
    navigator.clipboard.writeText(text).then(() => {
        if (window.showBxToast) showBxToast('Turnuva özeti kopyalandı', 'ok');
    }).catch(() => {
        if (window.showBxToast) showBxToast('Kopyalanamadı', 'error');
    });
}

function downloadTournamentCardPng() {
    const d = getLiveShareData();
    const cs = getComputedStyle(document.documentElement);
    const bg = cs.getPropertyValue('--bg').trim() || '#0A0B0A';
    const surface = cs.getPropertyValue('--surface').trim() || '#121412';
    const surface2 = cs.getPropertyValue('--surface-2').trim() || '#171A17';
    const border = cs.getPropertyValue('--border').trim() || '#2B322B';
    const text = cs.getPropertyValue('--text').trim() || '#ECEEEB';
    const muted = cs.getPropertyValue('--muted').trim() || '#98A298';
    const accent = cs.getPropertyValue('--accent').trim() || '#76E600';
    const accentFg = cs.getPropertyValue('--accent-fg').trim() || '#0A0B0A';
    const pos = cs.getPropertyValue('--pos').trim() || '#76E600';
    const neg = cs.getPropertyValue('--neg').trim() || '#F87171';

    const W = 1200, H = 630;
    const canvas = document.createElement('canvas');
    canvas.width = W;
    canvas.height = H;
    const ctx = canvas.getContext('2d');

    // Arka plan & üst şerit
    ctx.fillStyle = bg;
    ctx.fillRect(0, 0, W, H);
    ctx.fillStyle = accent;
    ctx.fillRect(0, 0, W, 8);

    // Dış çerçeve
    ctx.strokeStyle = border;
    ctx.lineWidth = 2;
    ctx.strokeRect(36, 36, W - 72, H - 72);

    // Marka etiketi
    ctx.font = '700 18px monospace';
    ctx.fillStyle = accent;
    ctx.fillText('BX // LEDGER', 64, 82);
    ctx.font = '500 16px monospace';
    ctx.fillStyle = muted;
    ctx.textAlign = 'right';
    ctx.fillText(`${d.date}  ·  ${d.format.toUpperCase()}`, W - 64, 82);
    ctx.textAlign = 'left';

    // Turnuva adı
    ctx.font = '700 42px sans-serif';
    ctx.fillStyle = text;
    ctx.fillText(d.name.slice(0, 38), 64, 146);

    // Derece rozeti
    if (d.placement) {
        ctx.font = '700 18px monospace';
        const pw = ctx.measureText(d.placement).width + 28;
        ctx.fillStyle = accent;
        ctx.fillRect(W - 64 - pw, 114, pw, 36);
        ctx.fillStyle = accentFg;
        ctx.textAlign = 'center';
        ctx.fillText(d.placement, W - 64 - pw / 2, 138);
        ctx.textAlign = 'left';
    }

    // KPI kutuları
    const kpis = [
        { label: 'SKOR', val: d.wlText, color: text },
        { label: 'TAKEN / GIVEN', val: `${d.taken} / ${d.given}`, color: text },
        { label: 'NET DIFF', val: d.diff > 0 ? `+${d.diff}` : `${d.diff}`, color: d.diff > 0 ? pos : d.diff < 0 ? neg : muted },
    ];
    const boxW = (W - 128 - 32) / 3;
    kpis.forEach((k, i) => {
        const bx = 64 + i * (boxW + 16);
        ctx.fillStyle = surface;
        ctx.fillRect(bx, 180, boxW, 96);
        ctx.strokeStyle = border;
        ctx.lineWidth = 1.5;
        ctx.strokeRect(bx, 180, boxW, 96);
        ctx.font = '600 14px monospace';
        ctx.fillStyle = muted;
        ctx.fillText(k.label, bx + 20, 210);
        ctx.font = '700 32px monospace';
        ctx.fillStyle = k.color;
        ctx.fillText(k.val, bx + 20, 254);
    });

    // Deste başlığı
    ctx.font = '700 15px monospace';
    ctx.fillStyle = muted;
    ctx.fillText('DECK KOMBOLARI', 64, 320);

    // Kombo satırları (en fazla 4)
    const combosToShow = d.combos.slice(0, 4);
    combosToShow.forEach((c, i) => {
        const ry = 338 + i * 62;
        ctx.fillStyle = i % 2 === 0 ? surface : surface2;
        ctx.fillRect(64, ry, W - 128, 52);
        ctx.strokeStyle = border;
        ctx.lineWidth = 1;
        ctx.strokeRect(64, ry, W - 128, 52);

        ctx.font = '700 16px monospace';
        ctx.fillStyle = accent;
        ctx.fillText(`#${i + 1}`, 82, ry + 32);

        ctx.font = '600 22px sans-serif';
        ctx.fillStyle = text;
        ctx.fillText(c.name.slice(0, 40), 124, ry + 33);

        ctx.textAlign = 'right';
        if (c.weight !== null) {
            ctx.font = '500 16px monospace';
            ctx.fillStyle = muted;
            ctx.fillText(`${c.weight.toFixed(2)}g`, W - 240, ry + 32);
        }
        ctx.font = '500 16px monospace';
        ctx.fillStyle = muted;
        ctx.fillText(`${c.taken}/${c.given}`, W - 150, ry + 32);

        const cDiffStr = c.diff > 0 ? `+${c.diff}` : `${c.diff}`;
        ctx.font = '700 22px monospace';
        ctx.fillStyle = c.diff > 0 ? pos : c.diff < 0 ? neg : muted;
        ctx.fillText(cDiffStr, W - 82, ry + 33);
        ctx.textAlign = 'left';
    });

    const link = document.createElement('a');
    const slug = d.name.toLowerCase().replace(/[^a-z0-9]+/gi, '-').replace(/^-|-$/g, '') || 'turnuva';
    link.download = `bx-ledger-${slug}.png`;
    link.href = canvas.toDataURL('image/png');
    link.click();
    if (window.showBxToast) showBxToast('PNG kart indirildi', 'ok');
}

function syncScoreHeat(el) {
    const val = parseInt(el.value, 10);
    if (!val || val <= 0) {
        el.classList.add('bx-score-zero');
    } else {
        el.classList.remove('bx-score-zero');
    }
}

function startEditCombo(comboId) {
    const data = COMBO_DATA[comboId];
    if (!data) return;

    const form = document.getElementById('combo-form');
    form.action = `/tournaments/${window.BX_TOURNAMENT_ID}/combos/${comboId}/edit`;

    document.getElementById('combo-form-title').textContent = `Komboyu Düzenle: ${data.display_name}`;
    document.getElementById('combo-submit-btn').textContent = 'Değişiklikleri Kaydet';
    document.getElementById('combo-cancel-btn').classList.remove('hidden');

    const ids = ['input-blade', 'input-lock_chip', 'input-main_blade', 'input-over_blade', 'input-assist_blade', 'input-ratchet', 'input-bit'];
    for (const id of ids) {
        const el = document.getElementById(id);
        if (el) el.value = '';
    }

    setComboLine(data.line_type === 'CX' ? 'CX' : 'BX_UX');

    const roleToInput = {
        blade: 'input-blade',
        lock_chip: 'input-lock_chip',
        main_blade: 'input-main_blade',
        over_blade: 'input-over_blade',
        assist_blade: 'input-assist_blade',
        ratchet: 'input-ratchet',
        bit: 'input-bit',
    };
    for (const [role, partName] of Object.entries(data.parts)) {
        const el = document.getElementById(roleToInput[role]);
        if (el) el.value = partName;
    }

    updateLiveWeight();
    form.scrollIntoView({ behavior: 'smooth', block: 'center' });
}

function cancelEditCombo() {
    const form = document.getElementById('combo-form');
    form.action = `/tournaments/${window.BX_TOURNAMENT_ID}/combos`;
    form.reset();

    document.getElementById('combo-form-title').textContent = 'Kombo Ekle';
    document.getElementById('combo-submit-btn').textContent = 'Desteye Ekle';
    document.getElementById('combo-cancel-btn').classList.add('hidden');

    setComboLine('BX_UX');
    updateLiveWeight();
}

const PART_LOOKUP = {};
const PARTS_BY_CAT = {};

for (const p of PARTS_META) {
    const bucket = p.category === 'ratchet_bit' ? 'bit' : p.category;
    if (!PART_LOOKUP[bucket]) PART_LOOKUP[bucket] = {};
    if (!PARTS_BY_CAT[bucket]) PARTS_BY_CAT[bucket] = [];
    PART_LOOKUP[bucket][p.name.toLowerCase()] = p;
    PARTS_BY_CAT[bucket].push(p);
}

function setComboLine(line) {
    document.getElementById('line_type_input').value = line;
    const bx = document.getElementById('bx-fields');
    const cx = document.getElementById('cx-fields');
    const btnBx = document.getElementById('btn-bx');
    const btnCx = document.getElementById('btn-cx');
    const reqBx = ['input-blade'];
    const reqCx = ['input-lock_chip', 'input-main_blade', 'input-assist_blade'];

    if (line === 'CX') {
        bx.classList.add('hidden');
        cx.classList.remove('hidden');
        btnCx.className = 'px-2.5 py-1 bg-th-accent text-th-accent-fg font-semibold cursor-pointer';
        btnBx.className = 'px-2.5 py-1 bg-th-surface text-th-muted hover:bg-th-surface3 cursor-pointer';
        reqBx.forEach(id => { const el = document.getElementById(id); if (el) el.required = false; });
        reqCx.forEach(id => { const el = document.getElementById(id); if (el) el.required = true; });
    } else {
        cx.classList.add('hidden');
        bx.classList.remove('hidden');
        btnBx.className = 'px-2.5 py-1 bg-th-accent text-th-accent-fg font-semibold cursor-pointer';
        btnCx.className = 'px-2.5 py-1 bg-th-surface text-th-muted hover:bg-th-surface3 cursor-pointer';
        reqBx.forEach(id => { const el = document.getElementById(id); if (el) el.required = true; });
        reqCx.forEach(id => { const el = document.getElementById(id); if (el) el.required = false; });
    }
    updateLiveWeight();
}

function onOwnedToggleChange() {
    const onlyOwned = document.getElementById('only-owned-toggle').checked;
    localStorage.setItem('bx_only_owned', onlyOwned ? '1' : '0');
}

// Özel Görselli & Tema Uyumlu Parça Combobox
let activeCombobox = null;

function closeActiveCombobox() {
    if (activeCombobox) {
        activeCombobox.panel.remove();
        activeCombobox = null;
    }
}

function escapeHtml(str) {
    return str.replace(/[&<>"']/g, (ch) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch]));
}

function getFilteredParts(cat, query) {
    const onlyOwned = document.getElementById('only-owned-toggle')?.checked;
    const pool = PARTS_BY_CAT[cat] || [];
    const q = query.trim().toLowerCase();
    const matched = pool.filter(p => {
        if (onlyOwned && !p.owned) return false;
        if (!q) return true;
        return p.name.toLowerCase().includes(q);
    });
    matched.sort((a, b) => {
        const aStarts = q && a.name.toLowerCase().startsWith(q) ? 0 : 1;
        const bStarts = q && b.name.toLowerCase().startsWith(q) ? 0 : 1;
        if (aStarts !== bStarts) return aStarts - bStarts;
        if (a.owned !== b.owned) return a.owned ? -1 : 1;
        return a.name.localeCompare(b.name);
    });
    return matched.slice(0, 40);
}

function renderCombobox(input) {
    const cat = input.dataset.partCat;
    const items = getFilteredParts(cat, input.value);

    let panel;
    if (activeCombobox && activeCombobox.input === input) {
        panel = activeCombobox.panel;
        activeCombobox.items = items;
        activeCombobox.idx = items.length ? 0 : -1;
    } else {
        closeActiveCombobox();
        panel = document.createElement('div');
        panel.className = 'bx-combo-dropdown absolute left-0 right-0 top-full mt-1 z-40 py-1';
        input.parentElement.appendChild(panel);
        activeCombobox = { input, panel, items, idx: items.length ? 0 : -1 };
    }

    if (!items.length) {
        panel.innerHTML = '<div class="px-3 py-2 font-mono text-xs text-th-dim">Eşleşen parça yok</div>';
        return;
    }

    panel.innerHTML = items.map((p, i) => {
        const thumb = p.image_url
            ? `<img src="${escapeHtml(p.image_url)}" alt="" loading="lazy" referrerpolicy="no-referrer" class="w-6 h-6 object-contain bg-th-surface2 border border-th-border2 rounded-[2px] shrink-0 p-0.5" />`
            : `<span class="w-6 h-6 bg-th-surface2 border border-th-border2 rounded-[2px] shrink-0 inline-flex items-center justify-center font-mono text-[9px] text-th-dim">—</span>`;
        const envBadge = p.owned
            ? `<span class="font-mono text-[9px] px-1 py-0 border border-th-accent text-th-accent rounded-[2px]">ENV</span>`
            : '';
        const weight = p.weight_g !== null
            ? `<span class="font-mono text-[11px] text-th-muted shrink-0">${p.weight_g.toFixed(2)}g</span>`
            : '';
        return `
            <button type="button" data-combo-idx="${i}"
                class="bx-combo-option w-full text-left px-2.5 py-1.5 flex items-center justify-between gap-2 text-xs text-th-text cursor-pointer transition ${i === 0 ? 'is-active' : ''}">
                <span class="flex items-center gap-2 min-w-0">
                    ${thumb}
                    <span class="font-medium truncate">${escapeHtml(p.name)}</span>
                    ${envBadge}
                </span>
                ${weight}
            </button>
        `;
    }).join('');

    panel.querySelectorAll('[data-combo-idx]').forEach(btn => {
        btn.addEventListener('mousedown', (e) => {
            e.preventDefault();
            const chosen = activeCombobox.items[Number(btn.dataset.comboIdx)];
            if (chosen) {
                input.value = chosen.name;
                updateLiveWeight();
            }
            closeActiveCombobox();
        });
    });
}

function setComboboxActiveIdx(nextIdx) {
    if (!activeCombobox || !activeCombobox.items.length) return;
    const len = activeCombobox.items.length;
    activeCombobox.idx = ((nextIdx % len) + len) % len;
    const opts = activeCombobox.panel.querySelectorAll('.bx-combo-option');
    opts.forEach((o, i) => {
        if (i === activeCombobox.idx) {
            o.classList.add('is-active');
            o.scrollIntoView({ block: 'nearest' });
        } else {
            o.classList.remove('is-active');
        }
    });
}

function initCustomComboboxes() {
    document.querySelectorAll('input[data-part-cat]').forEach(input => {
        input.addEventListener('focus', () => renderCombobox(input));
        input.addEventListener('input', () => renderCombobox(input));
        input.addEventListener('blur', () => {
            setTimeout(() => {
                if (activeCombobox && activeCombobox.input === input) closeActiveCombobox();
            }, 120);
        });
        input.addEventListener('keydown', (e) => {
            if (!activeCombobox || activeCombobox.input !== input) {
                if (e.key === 'ArrowDown') {
                    e.preventDefault();
                    renderCombobox(input);
                }
                return;
            }
            if (e.key === 'ArrowDown') {
                e.preventDefault();
                setComboboxActiveIdx(activeCombobox.idx + 1);
            } else if (e.key === 'ArrowUp') {
                e.preventDefault();
                setComboboxActiveIdx(activeCombobox.idx - 1);
            } else if (e.key === 'Enter' && activeCombobox.idx >= 0) {
                e.preventDefault();
                const chosen = activeCombobox.items[activeCombobox.idx];
                if (chosen) {
                    input.value = chosen.name;
                    updateLiveWeight();
                }
                closeActiveCombobox();
            } else if (e.key === 'Escape') {
                closeActiveCombobox();
            }
        });
    });
}

function updateLiveWeight() {
    const line = document.getElementById('line_type_input').value;
    const fields = line === 'CX'
        ? [
            ['lock_chip', 'input-lock_chip'],
            ['main_blade', 'input-main_blade'],
            ['over_blade', 'input-over_blade'],
            ['assist_blade', 'input-assist_blade'],
            ['ratchet', 'input-ratchet'],
            ['bit', 'input-bit'],
        ]
        : [
            ['blade', 'input-blade'],
            ['ratchet', 'input-ratchet'],
            ['bit', 'input-bit'],
        ];

    let sum = 0;
    let matchedCount = 0;
    let missingWeightCount = 0;
    const partsBreakdown = [];

    for (const [cat, id] of fields) {
        const el = document.getElementById(id);
        if (!el) continue;
        const val = el.value.trim().toLowerCase();
        if (!val) continue;
        const found = PART_LOOKUP[cat] ? PART_LOOKUP[cat][val] : null;
        if (found) {
            matchedCount++;
            if (found.weight_g !== null) {
                sum += found.weight_g;
                partsBreakdown.push(`${found.weight_g.toFixed(2)}g`);
            } else {
                missingWeightCount++;
                partsBreakdown.push('?');
            }
        }
    }

    const box = document.getElementById('live-weight-box');
    if (matchedCount === 0) {
        box.innerHTML = 'Ağırlık: <span class="text-th-text font-semibold">—</span>';
        return;
    }

    const breakdownText = partsBreakdown.join(' + ');
    if (missingWeightCount === 0) {
        box.innerHTML = `Toplam: <span class="text-th-pos font-semibold">${sum.toFixed(2)} g</span> <span class="text-th-dim">(${breakdownText})</span>`;
    } else {
        box.innerHTML = `Kısmi: <span class="text-th-warn font-semibold">~${sum.toFixed(2)} g</span> <span class="text-th-dim">(${breakdownText})</span>`;
    }
}

document.addEventListener('DOMContentLoaded', () => {
    const saved = localStorage.getItem('bx_only_owned');
    if (saved === '1' && window.BX_OWNED_COUNT > 0) {
        document.getElementById('only-owned-toggle').checked = true;
    }
    initCustomComboboxes();
    updateLiveWeight();
});
