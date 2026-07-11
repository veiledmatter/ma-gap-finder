const state = {
    topic: '',
    model: '',
    granularity: 'medium',
    opportunities: [],
    sortCol: null,
    sortAsc: true,
    polling: false,
    logEntries: [],
    lastLoggedStage: null,
};

const els = {
    topic: document.getElementById('topic'),
    query: document.getElementById('query'),
    yearFrom: document.getElementById('year-from'),
    yearTo: document.getElementById('year-to'),
    model: document.getElementById('model'),
    granularity: document.getElementById('granularity'),
    btnSearch: document.getElementById('btn-search'),
    btnExtract: document.getElementById('btn-extract'),
    btnAnalyze: document.getElementById('btn-analyze'),
    btnClear: document.getElementById('btn-clear'),
    topicTags: document.getElementById('topic-tags'),
    progressStatus: document.getElementById('progress-status'),
    progressTopic: document.getElementById('progress-topic'),
    progressModel: document.getElementById('progress-model'),
    progressCount: document.getElementById('progress-count'),
    progressBar: document.getElementById('progress-bar'),
    progressDetail: document.getElementById('progress-detail'),
    progressPmid: document.getElementById('progress-pmid'),
    progressEta: document.getElementById('progress-eta'),
    activityLog: document.getElementById('activity-log'),
    btnClearLog: document.getElementById('btn-clear-log'),
    statTotal: document.getElementById('stat-total'),
    statAnalyzed: document.getElementById('stat-analyzed'),
    statOpportunities: document.getElementById('stat-opportunities'),
    filterGap: document.getElementById('filter-gap'),
    filterPriority: document.getElementById('filter-priority'),
    resultsBody: document.getElementById('results-body'),
    btnDownloadOpportunities: document.getElementById('btn-download-opportunities'),
    btnDownloadPapers: document.getElementById('btn-download-papers'),
    btnDownloadReport: document.getElementById('btn-download-report'),
    modal: document.getElementById('modal'),
    modalBody: document.getElementById('modal-body'),
    modalClose: document.getElementById('modal-close'),
    toast: document.getElementById('toast'),
};

function showToast(message, type = 'info') {
    els.toast.textContent = message;
    els.toast.className = `toast ${type}`;
    setTimeout(() => els.toast.classList.add('hidden'), 4000);
}

function addLogEntry(message, type = 'info') {
    const entry = {
        time: new Date(),
        message,
        type,
    };
    state.logEntries.unshift(entry);
    if (state.logEntries.length > 100) {
        state.logEntries.pop();
    }
    renderLog();
}

function clearLog() {
    state.logEntries = [];
    renderLog();
}

function renderLog() {
    els.activityLog.innerHTML = '';
    if (!state.logEntries.length) {
        els.activityLog.innerHTML = '<div class="log-entry muted">No activity yet. Start a search to see live updates.</div>';
        return;
    }
    state.logEntries.forEach(entry => {
        const div = document.createElement('div');
        div.className = `log-entry ${entry.type}`;
        const timeStr = entry.time.toLocaleTimeString();
        div.innerHTML = `<span class="log-time">${timeStr}</span> <span class="log-message">${escapeHtml(entry.message)}</span>`;
        els.activityLog.appendChild(div);
    });
}

function escapeHtml(text) {
    const div = document.createElement('div');
    div.textContent = text;
    return div.innerHTML;
}

async function apiFetch(url, options = {}) {
    const res = await fetch(url, options);
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
        throw new Error(data.detail || `Request failed (${res.status})`);
    }
    return data;
}

async function loadModels() {
    try {
        const data = await apiFetch('/api/models');
        els.model.innerHTML = '';
        const models = data.models || [];
        models.forEach(m => {
            const opt = document.createElement('option');
            opt.value = m;
            opt.textContent = m;
            els.model.appendChild(opt);
        });
        if (models.length) {
            state.model = models[0];
        }
    } catch (e) {
        showToast(e.message, 'error');
    }
}

async function loadTopics() {
    try {
        const data = await apiFetch('/api/topics');
        els.topicTags.innerHTML = '';
        const topics = data.topics || [];
        if (!topics.length) {
            els.topicTags.innerHTML = '<span class="muted">No topics yet.</span>';
            return;
        }
        topics.forEach(topic => {
            const tag = document.createElement('span');
            tag.className = 'topic-tag' + (topic === dbSafeTopic(state.topic) ? ' active' : '');
            tag.textContent = topic;
            tag.onclick = () => loadTopic(topic);
            els.topicTags.appendChild(tag);
        });
    } catch (e) {
        console.error(e);
    }
}

function dbSafeTopic(topic) {
    return topic.toLowerCase().replace(/[^a-z0-9]+/g, '_').replace(/_+/g, '_').replace(/^_+|_+$/g, '').slice(0, 50) || 'untitled_topic';
}

async function loadTopic(safeName) {
    state.topic = safeName;
    els.topic.value = safeName;
    els.query.value = safeName;
    await updateStats();
    await loadOpportunities();
    await loadTopics();
}

function setLoading(loading) {
    els.btnSearch.disabled = loading;
    els.btnExtract.disabled = loading;
    els.btnAnalyze.disabled = loading;
    els.btnClear.disabled = loading;
}

async function doSearch() {
    const topic = els.topic.value.trim();
    const query = els.query.value.trim();
    if (!topic) {
        showToast('Topic name is required.', 'error');
        return;
    }
    state.topic = topic;
    state.model = els.model.value;
    setLoading(true);
    addLogEntry(`Starting PubMed search for "${topic}"...`, 'info');
    try {
        const data = await apiFetch('/api/search', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                topic,
                query: query || topic,
                year_from: parseInt(els.yearFrom.value, 10) || null,
                year_to: parseInt(els.yearTo.value, 10) || null,
            }),
        });
        showToast(data.message, 'info');
        addLogEntry(data.message, 'info');
        startPolling(topic);
        await loadTopics();
    } catch (e) {
        showToast(e.message, 'error');
        addLogEntry(`Search failed: ${e.message}`, 'error');
        setLoading(false);
    }
}

async function doExtract() {
    const topic = els.topic.value.trim();
    const model = els.model.value;
    if (!topic) {
        showToast('Topic name is required.', 'error');
        return;
    }
    state.topic = topic;
    state.model = model;
    setLoading(true);
    addLogEntry(`Starting PICO extraction for "${topic}" using ${model}...`, 'info');
    try {
        const data = await apiFetch('/api/extract', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ topic, model }),
        });
        showToast(data.message, 'success');
        addLogEntry(data.message, 'success');
        startPolling(topic);
    } catch (e) {
        showToast(e.message, 'error');
        addLogEntry(`Extraction failed: ${e.message}`, 'error');
        setLoading(false);
    }
}

async function doAnalyze() {
    const topic = els.topic.value.trim();
    const granularity = els.granularity.value;
    if (!topic) {
        showToast('Topic name is required.', 'error');
        return;
    }
    state.topic = topic;
    state.granularity = granularity;
    setLoading(true);
    addLogEntry(`Analyzing gaps for "${topic}" at ${granularity} granularity...`, 'info');
    try {
        const data = await apiFetch('/api/analyze', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ topic, granularity }),
        });
        showToast(data.message, 'success');
        addLogEntry(`Analysis complete: ${data.opportunities_found || 0} opportunities found.`, 'success');
        await updateStats();
        await loadOpportunities();
        await loadTopics();
    } catch (e) {
        showToast(e.message, 'error');
        addLogEntry(`Analysis failed: ${e.message}`, 'error');
    } finally {
        setLoading(false);
    }
}

async function doClear() {
    const topic = els.topic.value.trim();
    if (!topic) {
        showToast('Topic name is required.', 'error');
        return;
    }
    if (!confirm(`Clear all data for topic "${topic}"? This cannot be undone.`)) return;
    setLoading(true);
    try {
        await apiFetch('/api/clear', {
            method: 'DELETE',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ topic }),
        });
        showToast('Topic data cleared.', 'success');
        state.opportunities = [];
        renderTable();
        await updateStats();
        await loadTopics();
    } catch (e) {
        showToast(e.message, 'error');
    } finally {
        setLoading(false);
    }
}

function startPolling(topic) {
    if (state.polling) return;
    state.polling = true;
    els.progressTopic.textContent = topic;
    els.progressModel.textContent = state.model || '—';

    const poll = async () => {
        try {
            const data = await apiFetch(`/api/progress?topic=${encodeURIComponent(topic)}`);
            updateProgressUI(data);
            if (data.status === 'searching' || data.status === 'extracting' || data.status === 'analyzing') {
                setTimeout(poll, 1000);
            } else {
                state.polling = false;
                setLoading(false);
                await updateStats();
                if (data.status === 'idle' && state.opportunities.length === 0) {
                    await loadOpportunities();
                }
            }
        } catch (e) {
            console.error(e);
            state.polling = false;
            setLoading(false);
        }
    };
    poll();
}

function formatEta(seconds) {
    if (!isFinite(seconds) || seconds < 0) return null;
    if (seconds < 60) return `${Math.round(seconds)}s`;
    const mins = Math.floor(seconds / 60);
    const secs = Math.round(seconds % 60);
    if (mins < 60) return `${mins}m ${secs}s`;
    const hours = Math.floor(mins / 60);
    const remMins = mins % 60;
    return `${hours}h ${remMins}m`;
}

function setStageBadge(status) {
    els.progressStatus.className = 'stage-badge';
    const statusClassMap = {
        idle: 'idle',
        searching: 'searching',
        extracting: 'extracting',
        analyzing: 'analyzing',
        error: 'error',
    };
    els.progressStatus.classList.add(statusClassMap[status] || status);
}

function updateProgressUI(data) {
    const statusMap = {
        idle: 'Idle',
        searching: 'Searching PubMed',
        extracting: 'Extracting PICO',
        analyzing: 'Analyzing Gaps',
        error: 'Error',
    };

    const status = data.status || 'idle';
    const stage = data.stage || '';
    const totalFound = data.total_found || 0;
    const fetched = data.fetched_count || 0;
    const stored = data.stored_count || 0;
    const batch = data.batch || 0;
    const totalBatches = data.total_batches || 0;

    els.progressTopic.textContent = data.topic || '—';
    setStageBadge(status);
    els.progressStatus.textContent = statusMap[status] || status;

    // Log significant stage transitions once.
    const logKey = `${status}|${stage}|${totalFound}|${fetched}|${stored}`;
    if (state.lastLoggedStage !== logKey && (status === 'searching' || status === 'extracting' || status === 'analyzing')) {
        state.lastLoggedStage = logKey;
        if (status === 'searching') {
            if (stage === 'searching_pubmed') {
                addLogEntry(`Connected to PubMed. Searching for paper IDs...`, 'info');
            } else if (stage === 'fetching_papers' && totalFound > 0) {
                addLogEntry(`Found ${totalFound} paper IDs. Scraping abstracts in batches...`, 'info');
            } else if (stage === 'storing_papers') {
                addLogEntry(`Scraped ${fetched} abstracts with text. Storing in database...`, 'info');
            }
        } else if (status === 'extracting' && data.current_pmid) {
            addLogEntry(`Extracting PICO from PMID ${data.current_pmid} (${data.processed || 0}/${data.total || 0})...`, 'info');
        } else if (status === 'analyzing') {
            addLogEntry('Grouping papers and scoring opportunities...', 'info');
        }
    }

    if (status === 'searching') {
        if (stage === 'searching_pubmed') {
            els.progressCount.textContent = '—';
            els.progressBar.style.width = '5%';
            els.progressDetail.textContent = 'Connected to PubMed — searching for paper IDs...';
            els.progressPmid.textContent = '';
        } else if (stage === 'fetching_papers') {
            els.progressCount.textContent = `${fetched} / ${totalFound} scraped`;
            const pct = totalFound ? Math.round((fetched / totalFound) * 100) : 0;
            els.progressBar.style.width = `${pct}%`;
            els.progressDetail.textContent = `Found ${totalFound} papers. Scraping abstracts (batch ${batch} / ${totalBatches})...`;
            els.progressPmid.textContent = totalBatches ? `Batch ${batch} / ${totalBatches}` : '';
        } else if (stage === 'storing_papers') {
            els.progressCount.textContent = `${stored} / ${fetched} stored`;
            const pct = fetched ? Math.round((stored / fetched) * 100) : 0;
            els.progressBar.style.width = `${pct}%`;
            els.progressDetail.textContent = `Scraped ${fetched} abstracts. Saving ${stored} / ${fetched} papers to the database...`;
            els.progressPmid.textContent = '';
        } else {
            els.progressCount.textContent = '—';
            els.progressBar.style.width = '0%';
            els.progressDetail.textContent = data.message || 'Searching PubMed...';
            els.progressPmid.textContent = '';
        }

        els.statTotal.textContent = data.total || 0;
        els.progressEta.textContent = '';
        return;
    }

    if (status === 'error') {
        els.progressCount.textContent = '—';
        els.progressBar.style.width = '0%';
        els.progressDetail.textContent = data.message || 'An error occurred.';
        els.progressPmid.textContent = '';
        els.progressEta.textContent = '';
        return;
    }

    els.progressCount.textContent = `${data.processed || 0} / ${data.total || 0}`;
    const pct = data.total ? Math.round((data.processed / data.total) * 100) : 0;
    els.progressBar.style.width = `${pct}%`;
    els.progressPmid.textContent = data.current_pmid ? `PMID: ${data.current_pmid}` : '';
    els.progressDetail.textContent = data.message || (status === 'idle' ? 'Ready.' : statusMap[status]);

    // Total papers can grow during a search; keep it in sync.
    els.statTotal.textContent = data.total || 0;

    // Estimate time remaining based on speed so far.
    const isRunning = status === 'extracting' || status === 'analyzing';
    if (isRunning && data.started_at && data.total > 0 && data.processed > 0 && data.processed < data.total) {
        const elapsedMs = Date.now() - new Date(data.started_at).getTime();
        const msPerItem = elapsedMs / data.processed;
        const remaining = data.total - data.processed;
        const etaSec = (remaining * msPerItem) / 1000;
        const etaText = formatEta(etaSec);
        els.progressEta.textContent = etaText ? `ETA: ${etaText}` : '';
    } else {
        els.progressEta.textContent = '';
    }
}

async function updateStats() {
    const topic = state.topic;
    if (!topic) {
        els.statTotal.textContent = '0';
        els.statAnalyzed.textContent = '0';
        els.statOpportunities.textContent = '0';
        return;
    }
    try {
        const data = await apiFetch(`/api/stats?topic=${encodeURIComponent(topic)}&granularity=${state.granularity}`);
        els.statTotal.textContent = data.total_papers || 0;
        els.statAnalyzed.textContent = data.analyzed_papers || 0;
        els.statOpportunities.textContent = data.opportunities || 0;
    } catch (e) {
        console.error(e);
    }
}

async function loadOpportunities() {
    const topic = state.topic;
    if (!topic) return;
    const granularity = els.granularity.value;
    const gapType = els.filterGap.value;
    const priority = els.filterPriority.value;
    try {
        const url = new URL('/api/opportunities', window.location.origin);
        url.searchParams.set('topic', topic);
        url.searchParams.set('granularity', granularity);
        if (gapType) url.searchParams.set('gap_type', gapType);
        if (priority) url.searchParams.set('priority', priority);
        const data = await apiFetch(url.toString());
        state.opportunities = data.opportunities || [];
        renderTable();
    } catch (e) {
        showToast(e.message, 'error');
    }
}

function getOutcomeCell(row) {
    if (state.granularity === 'broad') {
        return row.outcome_domain || '—';
    } else if (state.granularity === 'medium') {
        return `${row.outcome_domain || '—'} / ${row.outcome_specific || '—'}`;
    } else {
        return row.outcome_specific || row.outcome_domain || '—';
    }
}

function renderTable() {
    const rows = [...state.opportunities];
    if (state.sortCol) {
        rows.sort((a, b) => {
            let va = a[state.sortCol];
            let vb = b[state.sortCol];
            if (state.sortCol === 'outcome') {
                va = getOutcomeCell(a);
                vb = getOutcomeCell(b);
            }
            if (typeof va === 'number' && typeof vb === 'number') {
                return state.sortAsc ? va - vb : vb - va;
            }
            va = String(va || '').toLowerCase();
            vb = String(vb || '').toLowerCase();
            if (va < vb) return state.sortAsc ? -1 : 1;
            if (va > vb) return state.sortAsc ? 1 : -1;
            return 0;
        });
    }

    els.resultsBody.innerHTML = '';
    if (!rows.length) {
        els.resultsBody.innerHTML = `
            <tr>
                <td colspan="12" class="muted center">No opportunities found. Run Analyze Gaps first.</td>
            </tr>
        `;
        return;
    }

    rows.forEach(row => {
        const tr = document.createElement('tr');
        tr.innerHTML = `
            <td class="priority-${(row.priority || '').toLowerCase()}">${row.priority || '—'}</td>
            <td><span class="gap-type">${row.gap_type || '—'}</span></td>
            <td>${row.population_normalized || '—'}</td>
            <td>${row.intervention_class || '—'}</td>
            <td>${row.comparison_class || '—'}</td>
            <td>${getOutcomeCell(row)}</td>
            <td>${row.rct_count ?? 0}</td>
            <td>${row.cohort_count ?? 0}</td>
            <td>${row.ma_count ?? 0}</td>
            <td>${row.newest_study_year || '—'}</td>
            <td>${row.newest_ma_year || '—'}</td>
            <td>${row.rationale || '—'}</td>
        `;
        tr.onclick = () => openModal(row.id);
        els.resultsBody.appendChild(tr);
    });
}

async function openModal(groupId) {
    const topic = state.topic;
    const granularity = els.granularity.value;
    try {
        const data = await apiFetch(`/api/opportunities/${groupId}/papers?topic=${encodeURIComponent(topic)}&granularity=${granularity}`);
        const papers = data.papers || [];
        els.modalBody.innerHTML = '';
        if (!papers.length) {
            els.modalBody.innerHTML = '<p class="muted">No papers found for this group.</p>';
        } else {
            papers.forEach(p => {
                const card = document.createElement('div');
                card.className = 'paper-card';
                card.innerHTML = `
                    <h4>${p.title || 'Untitled'}</h4>
                    <div class="paper-meta">
                        <span>PMID: ${p.pmid || '—'}</span>
                        <span>Year: ${p.year || '—'}</span>
                        <span>Study Type: ${p.study_type || '—'}</span>
                    </div>
                    <div class="paper-detail"><strong>Intervention:</strong> ${p.intervention || '—'} (${p.intervention_class || '—'})</div>
                    <div class="paper-detail"><strong>Outcome:</strong> ${p.outcome || '—'} (${p.outcome_domain || '—'} / ${p.outcome_specific || '—'})</div>
                    <div class="paper-detail"><strong>Population:</strong> ${p.population || '—'} (${p.population_normalized || '—'})</div>
                    <div class="paper-detail"><strong>Comparison:</strong> ${p.comparison || '—'} (${p.comparison_class || '—'})</div>
                `;
                els.modalBody.appendChild(card);
            });
        }
        els.modal.classList.remove('hidden');
    } catch (e) {
        showToast(e.message, 'error');
    }
}

function closeModal() {
    els.modal.classList.add('hidden');
}

function setupSorting() {
    document.querySelectorAll('th.sortable').forEach(th => {
        th.addEventListener('click', () => {
            const col = th.dataset.col;
            if (state.sortCol === col) {
                state.sortAsc = !state.sortAsc;
            } else {
                state.sortCol = col;
                state.sortAsc = true;
            }
            renderTable();
        });
    });
}

function downloadFile(url) {
    const a = document.createElement('a');
    a.href = url;
    a.download = '';
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
}

function init() {
    loadModels();
    loadTopics();
    setupSorting();

    els.topic.addEventListener('input', () => {
        if (!els.query.dataset.edited) {
            els.query.value = els.topic.value;
        }
    });

    els.query.addEventListener('input', () => {
        els.query.dataset.edited = 'true';
    });

    els.model.addEventListener('change', () => {
        state.model = els.model.value;
        els.progressModel.textContent = state.model;
    });

    els.granularity.addEventListener('change', () => {
        state.granularity = els.granularity.value;
    });

    els.btnSearch.addEventListener('click', doSearch);
    els.btnExtract.addEventListener('click', doExtract);
    els.btnAnalyze.addEventListener('click', doAnalyze);
    els.btnClear.addEventListener('click', doClear);

    els.filterGap.addEventListener('change', loadOpportunities);
    els.filterPriority.addEventListener('change', loadOpportunities);

    els.btnDownloadOpportunities.addEventListener('click', () => {
        if (!state.topic) return showToast('Select a topic first.', 'error');
        downloadFile(`/api/download/opportunities?topic=${encodeURIComponent(state.topic)}&granularity=${state.granularity}&format=csv`);
    });

    els.btnDownloadPapers.addEventListener('click', () => {
        if (!state.topic) return showToast('Select a topic first.', 'error');
        downloadFile(`/api/download/papers?topic=${encodeURIComponent(state.topic)}&format=csv`);
    });

    els.btnDownloadReport.addEventListener('click', () => {
        if (!state.topic) return showToast('Select a topic first.', 'error');
        downloadFile(`/api/download/report?topic=${encodeURIComponent(state.topic)}&granularity=${state.granularity}`);
    });

    els.modalClose.addEventListener('click', closeModal);
    els.modal.addEventListener('click', e => {
        if (e.target === els.modal) closeModal();
    });

    els.btnClearLog.addEventListener('click', clearLog);
}

init();
