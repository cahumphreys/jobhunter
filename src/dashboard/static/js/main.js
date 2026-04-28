/* ── Chart.js Initialization ── */

const COLORS = {
    accent: '#4f6df5',
    success: '#22c55e',
    warning: '#eab308',
    danger: '#ef4444',
    gray: '#9ca3af',
    accentLight: 'rgba(79,109,245,0.15)',
    successLight: 'rgba(34,197,94,0.15)',
    warningLight: 'rgba(234,179,8,0.15)',
};

function initScoreChart(canvasId, data) {
    const ctx = document.getElementById(canvasId);
    if (!ctx) return;
    new Chart(ctx, {
        type: 'pie',
        data: {
            labels: ['60-74', '75-89', '90-100'],
            datasets: [{
                data: [data['60-74'], data['75-89'], data['90-100']],
                backgroundColor: [COLORS.warning, COLORS.success, '#6366f1'],
                borderWidth: 2,
                borderColor: '#1a1f36',
            }]
        },
        options: {
            responsive: true,
            maintainAspectRatio: false,
            plugins: {
                legend: {
                    position: 'bottom',
                    labels: { color: '#94a3b8', padding: 16, usePointStyle: true }
                }
            }
        }
    });
}

function initSourceChart(canvasId, data) {
    const ctx = document.getElementById(canvasId);
    if (!ctx) return;
    const labels = Object.keys(data);
    const values = Object.values(data);
    const colors = [COLORS.accent, COLORS.success, COLORS.warning, '#8b5cf6', '#ec4899', '#06b6d4', '#f97316'];
    new Chart(ctx, {
        type: 'doughnut',
        data: {
            labels: labels,
            datasets: [{
                data: values,
                backgroundColor: colors.slice(0, labels.length),
                borderWidth: 2,
                borderColor: '#fff',
            }]
        },
        options: {
            responsive: true,
            maintainAspectRatio: false,
            plugins: {
                legend: { position: 'bottom', labels: { padding: 16, font: { size: 12 } } }
            },
            cutout: '55%',
        }
    });
}

function initDailyChart(canvasId, data) {
    const ctx = document.getElementById(canvasId);
    if (!ctx) return;
    const labels = Object.keys(data).map(d => d.slice(5));
    const values = Object.values(data);
    new Chart(ctx, {
        type: 'bar',
        data: {
            labels: labels,
            datasets: [{
                label: 'Jobs Found',
                data: values,
                backgroundColor: COLORS.accentLight,
                borderColor: COLORS.accent,
                borderWidth: 2,
                borderRadius: 4,
                barPercentage: 0.7,
            }]
        },
        options: {
            responsive: true,
            maintainAspectRatio: false,
            plugins: { legend: { display: false } },
            scales: {
                y: { beginAtZero: true, ticks: { precision: 0 } },
                x: { grid: { display: false } }
            }
        }
    });
}

/* ── Job Browser ── */

let currentSort = { by: 'combined_score', dir: 'desc' };
let currentPage = 1;
let mobileAllJobs = [];
let mobileShown = 0;
const MOBILE_PER_PAGE = 20;
let showExpiredActive = false;

function isMobileView() {
    return window.innerWidth <= 768;
}

function initJobBrowser() {
    loadJobs();
    initModal();

    // Desktop filter events
    var applyBtn = document.getElementById('applyFilters');
    var clearBtn = document.getElementById('clearFilters');
    var searchInput = document.getElementById('searchInput');
    if (applyBtn) applyBtn.addEventListener('click', () => { currentPage = 1; loadJobs(); });
    if (clearBtn) clearBtn.addEventListener('click', clearFilters);
    if (searchInput) searchInput.addEventListener('keydown', e => { if (e.key === 'Enter') { currentPage = 1; loadJobs(); } });

    var slider = document.getElementById('minScore');
    var sliderVal = document.getElementById('minScoreVal');
    if (slider) {
        slider.addEventListener('input', () => { sliderVal.textContent = slider.value; });
    }

    document.querySelectorAll('.sortable').forEach(th => {
        th.addEventListener('click', () => {
            const col = th.dataset.sort;
            if (currentSort.by === col) {
                currentSort.dir = currentSort.dir === 'desc' ? 'asc' : 'desc';
            } else {
                currentSort = { by: col, dir: 'desc' };
            }
            document.querySelectorAll('.sortable').forEach(t => t.classList.remove('sort-asc', 'sort-desc'));
            th.classList.add(currentSort.dir === 'asc' ? 'sort-asc' : 'sort-desc');
            currentPage = 1;
            loadJobs();
        });
    });

    // Mobile filter events
    initMobileFilters();
}

function initMobileFilters() {
    var filterToggle = document.getElementById('mFilterToggle');
    var filterOverlay = document.getElementById('mFilterOverlay');
    var filterClose = document.getElementById('mFilterClose');
    var mApply = document.getElementById('mApplyFilters');
    var mClear = document.getElementById('mClearFilters');
    var mSearch = document.getElementById('mSearchInput');
    var mSort = document.getElementById('mSortBy');
    var mSlider = document.getElementById('mMinScore');
    var mSliderVal = document.getElementById('mMinScoreVal');
    var loadMoreBtn = document.getElementById('loadMoreBtn');

    if (!filterToggle) return;

    filterToggle.addEventListener('click', () => {
        filterOverlay.classList.add('open');
    });

    filterClose.addEventListener('click', () => {
        filterOverlay.classList.remove('open');
    });

    filterOverlay.addEventListener('click', (e) => {
        if (e.target === filterOverlay) filterOverlay.classList.remove('open');
    });

    mApply.addEventListener('click', () => {
        filterOverlay.classList.remove('open');
        currentPage = 1;
        mobileShown = 0;
        mobileAllJobs = [];
        loadJobs();
        updateMobileFilterBadge();
    });

    mClear.addEventListener('click', () => {
        mSearch.value = '';
        mSlider.value = 0;
        mSliderVal.textContent = '0';
        document.getElementById('mSourceFilter').value = '';
        document.getElementById('mStatusFilter').value = '';
        document.getElementById('mLocationFilter').value = '';
        document.getElementById('mSalaryMin').value = '';
        var mgf = document.getElementById('mGapFitFilter');
        if (mgf) mgf.value = '';
        filterOverlay.classList.remove('open');
        currentPage = 1;
        mobileShown = 0;
        mobileAllJobs = [];
        loadJobs();
        updateMobileFilterBadge();
    });

    mSearch.addEventListener('keydown', (e) => {
        if (e.key === 'Enter') {
            currentPage = 1;
            mobileShown = 0;
            mobileAllJobs = [];
            loadJobs();
        }
    });

    mSort.addEventListener('change', () => {
        var parts = mSort.value.split('-');
        currentSort = { by: parts[0], dir: parts[1] };
        currentPage = 1;
        mobileShown = 0;
        mobileAllJobs = [];
        loadJobs();
    });

    if (mSlider) {
        mSlider.addEventListener('input', () => { mSliderVal.textContent = mSlider.value; });
    }

    if (loadMoreBtn) {
        loadMoreBtn.addEventListener('click', () => {
            mobileShown += MOBILE_PER_PAGE;
            renderMobileCards(false);
        });
    }
}

function updateMobileFilterBadge() {
    var count = 0;
    var mSlider = document.getElementById('mMinScore');
    if (mSlider && parseInt(mSlider.value) > 0) count++;
    if (document.getElementById('mSourceFilter') && document.getElementById('mSourceFilter').value) count++;
    if (document.getElementById('mStatusFilter') && document.getElementById('mStatusFilter').value) count++;
    if (document.getElementById('mLocationFilter') && document.getElementById('mLocationFilter').value) count++;
    if (document.getElementById('mSalaryMin') && document.getElementById('mSalaryMin').value) count++;
    if (document.getElementById('mGapFitFilter') && document.getElementById('mGapFitFilter').value) count++;

    var btn = document.getElementById('mFilterToggle');
    if (count > 0) {
        btn.innerHTML = 'Filters <span class="filter-count-badge">' + count + '</span>';
    } else {
        btn.textContent = 'Filters';
    }
}

function getFilters() {
    const params = new URLSearchParams();

    if (isMobileView()) {
        var mSearch = document.getElementById('mSearchInput');
        var mSlider = document.getElementById('mMinScore');
        var mSource = document.getElementById('mSourceFilter');
        var mStatus = document.getElementById('mStatusFilter');
        var mLocationTier = document.getElementById('mLocationTierFilter');
        var mSalary = document.getElementById('mSalaryMin');

        if (mSearch && mSearch.value.trim()) params.set('search', mSearch.value.trim());
        if (mSlider && parseInt(mSlider.value) > 0) params.set('min_score', mSlider.value);
        if (mSource && mSource.value) params.set('source', mSource.value);
        if (mStatus && mStatus.value) params.set('status', mStatus.value);
        if (mLocationTier && mLocationTier.value) params.set('location_tier', mLocationTier.value);
        if (mSalary && mSalary.value) params.set('salary_min', mSalary.value);
        var mGapFit = document.getElementById('mGapFitFilter');
        if (mGapFit && mGapFit.value) params.set('min_gap_fit', mGapFit.value);
        // Load all matching on mobile (we paginate client-side with Load More)
        params.set('per_page', 200);
    } else {
        const search = document.getElementById('searchInput');
        const minScore = document.getElementById('minScore');
        const source = document.getElementById('sourceFilter');
        const status = document.getElementById('statusFilter');
        const salaryMin = document.getElementById('salaryMin');
        const dateFrom = document.getElementById('dateFrom');
        const dateTo = document.getElementById('dateTo');

        if (search && search.value.trim()) params.set('search', search.value.trim());
        if (minScore && minScore.value > 0) params.set('min_score', minScore.value);
        if (source && source.value) params.set('source', source.value);
        if (status && status.value) params.set('status', status.value);
        const locationTier = document.getElementById('locationTierFilter');
        if (salaryMin && salaryMin.value) params.set('salary_min', salaryMin.value);
        if (dateFrom && dateFrom.value) params.set('date_from', dateFrom.value);
        if (dateTo && dateTo.value) params.set('date_to', dateTo.value);
        if (locationTier && locationTier.value) params.set('location_tier', locationTier.value);
        const gapFit = document.getElementById('gapFitFilter');
        if (gapFit && gapFit.value) params.set('min_gap_fit', gapFit.value);
        params.set('per_page', 50);
    }

    params.set('sort_by', currentSort.by);
    params.set('sort_dir', currentSort.dir);
    params.set('page', currentPage);
    if (newTodayActive) params.set('new_today', '1');
    if (closingSoonActive) params.set('closing_soon', '1');
    if (freshPostingsActive) params.set('fresh_postings', '1');
    if (showExpiredActive) params.set('show_expired', '1');
    if (climateTechActive) params.set('category', 'Climate Tech');
    if (consultingActive) params.set('category', 'Consulting');

    return params;
}

function clearFilters() {
    document.getElementById('searchInput').value = '';
    document.getElementById('minScore').value = 0;
    document.getElementById('minScoreVal').textContent = '0';
    document.getElementById('sourceFilter').value = '';
    document.getElementById('statusFilter').value = '';
    document.getElementById('salaryMin').value = '';
    document.getElementById('dateFrom').value = '';
    document.getElementById('dateTo').value = '';
    var ltf = document.getElementById('locationTierFilter');
    if (ltf) ltf.value = '';
    var gff = document.getElementById('gapFitFilter');
    if (gff) gff.value = '';
    currentPage = 1;
    currentSort = { by: 'combined_score', dir: 'desc' };
    document.querySelectorAll('.sortable').forEach(t => t.classList.remove('sort-asc', 'sort-desc'));
    loadJobs();
}

function loadJobs() {
    const params = getFilters();
    fetch('/api/jobs?' + params.toString())
        .then(r => r.json())
        .then(data => {
            if (isMobileView()) {
                mobileAllJobs = data.jobs;
                mobileShown = MOBILE_PER_PAGE;
                renderMobileCards(true);
                var mCount = document.getElementById('mJobCount');
                if (mCount) mCount.textContent = data.total + ' jobs';
            } else {
                renderJobs(data.jobs);
                renderPagination(data.page, data.pages, data.total);
                var jCount = document.getElementById('jobCount');
                if (jCount) jCount.textContent = data.total + ' jobs found';
            }
        })
        .catch(err => {
            if (isMobileView()) {
                var mc = document.getElementById('mobileJobCards');
                if (mc) mc.innerHTML = '<div class="loading">Error loading jobs</div>';
            } else {
                var tb = document.getElementById('jobsBody');
                if (tb) tb.innerHTML = '<tr><td colspan="9" class="loading">Error loading jobs</td></tr>';
            }
        });
}

function renderMobileCards(reset) {
    var container = document.getElementById('mobileJobCards');
    if (!container) return;

    var visible = mobileAllJobs.slice(0, mobileShown);

    if (reset) {
        container.innerHTML = '';
    }

    if (mobileAllJobs.length === 0) {
        container.innerHTML = '<div class="loading">No jobs match your filters</div>';
        document.getElementById('mobileLoadMore').style.display = 'none';
        return;
    }

    // Only render new cards when appending
    var startIdx = reset ? 0 : mobileShown - MOBILE_PER_PAGE;
    if (startIdx < 0) startIdx = 0;

    if (reset) container.innerHTML = '';

    var frag = document.createDocumentFragment();
    for (var i = startIdx; i < visible.length; i++) {
        frag.appendChild(createMobileJobCard(visible[i]));
    }

    if (reset) container.innerHTML = '';
    container.appendChild(frag);

    // Show/hide load more
    var loadMore = document.getElementById('mobileLoadMore');
    if (loadMore) {
        loadMore.style.display = mobileShown < mobileAllJobs.length ? 'block' : 'none';
    }
}

function createMobileJobCard(j) {
    var card = document.createElement('div');
    card.className = 'mobile-job-card';
    card.dataset.jobId = j.job_id;

    var postedDate = j.posted_date || j.first_seen_date;
    var rc = recencyClass(postedDate);
    var isNew = isNewToday(j.first_seen_date);
    var isExpired = j.status === 'expired';

    if (isExpired) card.classList.add('mjc-expired');
    if (isNew) card.classList.add('mjc-new-today');
    if (j.urgency === 'critical' || j.urgency === 'urgent') card.classList.add('deadline-' + j.urgency);

    var salaryHtml = '';
    if (j.salary_min || j.salary_max) {
        salaryHtml = '<span class="mjc-salary">' + fmtSalary(j.salary_min, j.salary_max).replace(/<[^>]+>/g, '') + '</span>';
    } else {
        salaryHtml = '<span class="mjc-no-salary">Not listed</span>';
    }

    var newPill = isNew ? '<span class="new-pill">NEW</span>' : '';
    var isRemoved = isExpired && j.expired_reason && j.expired_reason.indexOf('posting') >= 0;
    var expiredPill = isExpired
        ? '<span class="expired-badge">' + (isRemoved ? '\u26A0\uFE0F REMOVED' : 'EXPIRED') + '</span>'
        : '';

    // Urgency badge for mobile
    var urgBadge = '';
    if (isExpired) {
        urgBadge = '<span class="mjc-urgency-badge expired">' + (isRemoved ? '\u26A0\uFE0F Posting removed' : 'Expired') + '</span>';
    } else if (j.urgency === 'critical') {
        var daysLeft = j.deadline_date ? Math.round((new Date(j.deadline_date+'T00:00:00') - new Date(new Date().toDateString())) / 86400000) : '?';
        urgBadge = '<span class="mjc-urgency-badge critical">Closes in ' + daysLeft + 'd!</span>';
    } else if (j.urgency === 'urgent') {
        var daysLeft2 = j.deadline_date ? Math.round((new Date(j.deadline_date+'T00:00:00') - new Date(new Date().toDateString())) / 86400000) : '?';
        urgBadge = '<span class="mjc-urgency-badge urgent">' + daysLeft2 + 'd left</span>';
    } else if (j.staleness === 'fresh') {
        var dAgo = j.posted_date ? daysSince(j.posted_date) : daysSince(j.first_seen_date);
        urgBadge = '<span class="mjc-urgency-badge fresh">New ' + dAgo + 'd ago</span>';
    }

    card.innerHTML =
        urgBadge +
        '<div class="mjc-top">' +
            '<span class="mjc-score score-circle ' + scoreClass(j.score) + '">' + j.score + '</span>' +
            (j.gap_fit_score != null ? '<span class="mjc-fit fit-badge-sm ' + fitClass(j.gap_fit_score) + '">' + j.gap_fit_score + '</span>' : '') +
            '<span class="mjc-title' + (isExpired ? ' expired-title' : '') + '">' + esc(j.title) + '</span>' +
            expiredPill + newPill +
        '</div>' +
        '<div class="mjc-company"><a href="#" class="company-name-link" onclick="event.stopPropagation(); openCompanyDetail(\'' + esc(j.company).replace(/'/g, "\\'") + '\'); return false">' + esc(j.company) + '</a>' + (j.former_employer ? ' <span class="former-employer-badge">🔄 Former employer</span>' : '') + (j.location ? ' - ' + locationTierHtml(j.location_tier, j.location) : '') + '</div>' +
        '<div class="mjc-bottom">' +
            salaryHtml +
            '<div style="display:flex;gap:6px;align-items:center">' +
                '<span class="platform-badge platform-' + (j.source === 'google_jobs' ? 'none' : j.source) + '" style="font-size:10px;padding:1px 6px">' + esc(j.source) + '</span>' +
                (j.found_on_sources && j.found_on_sources.includes(',') ? '<span class="multi-source-badge-sm">' + j.found_on_sources.split(', ').length + ' src</span>' : '') +
                '<span class="recency-dot ' + rc + '"></span>' +
                '<span style="font-size:11px;color:var(--text-muted)">' + relativeTime(postedDate) + '</span>' +
            '</div>' +
        '</div>' +
        '<div class="mjc-meta">' +
            '<span class="status-badge status-' + (j.status || 'new') + '" style="font-size:10px">' + (j.status || 'new') + '</span>' +
        '</div>';

    card.addEventListener('click', function(e) {
        if (e.target.closest('.mjc-actions') || e.target.closest('a') || e.target.closest('select')) return;
        toggleMobileCardExpand(card, j);
    });

    return card;
}

function toggleMobileCardExpand(card, job) {
    var existing = card.querySelector('.mjc-expanded');
    if (existing) {
        existing.remove();
        return;
    }

    // Collapse any other expanded card
    document.querySelectorAll('.mjc-expanded').forEach(function(el) { el.remove(); });

    var expanded = document.createElement('div');
    expanded.className = 'mjc-expanded';

    var desc = job.description || 'No description available.';
    var plainDesc = (function(){ var d = document.createElement('div'); d.innerHTML = desc; return d.textContent || d.innerText || ''; })();
    var truncated = plainDesc.length > 300;
    var descText = truncated ? plainDesc.substring(0, 300) + '...' : sanitizeHtml(desc);

    expanded.innerHTML =
        '<div class="mjc-description" id="mjcDesc-' + job.job_id + '">' + descText + '</div>' +
        (truncated ? '<button class="mjc-read-more" data-full="0" onclick="toggleMobileDesc(this, \'' + job.job_id + '\')">Read more</button>' : '') +
        '<div class="mjc-actions">' +
            (job.url ? (job.status === 'expired' && job.expired_reason && job.expired_reason.indexOf('posting') >= 0
                ? '<span class="btn btn-secondary btn-sm" style="opacity:0.5;cursor:default">\u26A0\uFE0F Posting no longer available</span>'
                : '<a href="' + job.url + '" target="_blank" class="btn btn-primary btn-sm">Open Listing</a>') : '') +
            '<select class="status-select-inline" data-id="' + job.job_id + '" onchange="updateStatusInline(this)" onclick="event.stopPropagation()">' +
                ['new','saved','applied','screening','interviewing','offer','accepted','withdrew','rejected','monitoring','not_interested','skipped'].map(function(s) {
                    return '<option value="' + s + '" ' + (s === (job.status || 'new') ? 'selected' : '') + '>' + s + '</option>';
                }).join('') +
            '</select>' +
            '<button class="btn btn-secondary btn-sm" onclick="event.stopPropagation(); quickSkip(\'' + job.job_id + '\', this)">Skip</button>' +
        '</div>';

    // Store full description for read-more
    expanded.dataset.fullDesc = desc;

    card.appendChild(expanded);
}

function toggleMobileDesc(btn, jobId) {
    var descEl = document.getElementById('mjcDesc-' + jobId);
    var expanded = btn.closest('.mjc-expanded');
    if (!descEl || !expanded) return;

    if (btn.dataset.full === '0') {
        descEl.innerHTML = sanitizeHtml(expanded.dataset.fullDesc);
        btn.textContent = 'Show less';
        btn.dataset.full = '1';
    } else {
        var plain = (function(){ var d = document.createElement('div'); d.innerHTML = expanded.dataset.fullDesc; return d.textContent || d.innerText || ''; })();
        descEl.textContent = plain.substring(0, 300) + '...';
        btn.textContent = 'Read more';
        btn.dataset.full = '0';
    }
}

function quickSkip(jobId, btn) {
    fetch('/jobs/' + jobId + '/status', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ status: 'skipped' })
    }).then(function(r) {
        if (r.ok) {
            var card = btn.closest('.mobile-job-card');
            if (card) {
                card.style.opacity = '0.4';
                var badges = card.querySelectorAll('.status-badge');
                badges.forEach(function(b) { b.className = 'status-badge status-skipped'; b.textContent = 'skipped'; });
            }
        }
    });
}

function scoreClass(score) {
    if (score >= 75) return 'score-high';
    if (score >= 50) return 'score-mid';
    return 'score-low';
}

function fitClass(score) {
    if (score == null) return 'fit-none';
    if (score >= 85) return 'fit-strong';
    if (score >= 70) return 'fit-good';
    if (score >= 55) return 'fit-stretch';
    if (score >= 40) return 'fit-reach';
    return 'fit-longshot';
}

function fitLabel(score) {
    if (score == null) return '—';
    if (score >= 85) return 'Strong';
    if (score >= 70) return 'Good';
    if (score >= 55) return 'Stretch';
    if (score >= 40) return 'Reach';
    return 'Long shot';
}

function scopeBadgeHtml(scopeType) {
    if (!scopeType || scopeType === 'unknown') return '';
    var labels = {
        'ap_p2p_te': { text: 'AP/P2P', cls: 'scope-match' },
        'transformation_pmo': { text: 'Transformation/PMO', cls: 'scope-transformation' },
        'gl_controller': { text: 'GL/Close', cls: 'scope-adjacent' },
        'strategy': { text: 'Strategy', cls: 'scope-adjacent' },
        'industrial': { text: 'Industrial', cls: 'scope-wrong' },
        'mixed': { text: 'Mixed', cls: 'scope-mixed' },
    };
    var info = labels[scopeType];
    if (!info) return '';
    return ' <span class="scope-badge ' + info.cls + '">' + info.text + '</span>';
}

function combinedScore(rankScore, fitScore) {
    var r = rankScore || 0;
    var f = fitScore || 0;
    return Math.round(r * 0.6 + f * 0.4);
}

const _STATUS_LABELS = {
    saved: 'Saved', applied: 'Applied', screening: 'Screening',
    interviewing: 'Interviewing', offer: 'Offer', offered: 'Offer',
    accepted: 'Accepted', withdrew: 'Withdrawn', rejected: 'Rejected',
    monitoring: 'Monitoring', not_interested: 'Not interested',
    new: 'New', expired: 'Expired', skipped: 'Skipped',
};
const _REASON_LABELS_WITHDREW = {
    comp_too_low: 'Comp too low', location_mismatch: 'Location mismatch',
    culture_concern: 'Culture concern', better_offer: 'Better offer',
    role_scope_mismatch: 'Role scope mismatch', timing: 'Timing',
    ethics: 'Ethics', other: 'Other',
};
const _REASON_LABELS_REJECTED = {
    no_response: 'No response', after_application: 'After application',
    after_screen: 'After screen', after_interview: 'After interview',
    role_paused: 'Role paused', internal_hire: 'Internal hire', other: 'Other',
};

function trackerHistoryHtml(job) {
    if (!job.status_updated_date && !job.tracker_reason && !job.tracker_notes) return '';
    const parts = [];
    const statusLabel = _STATUS_LABELS[(job.status || '').toLowerCase()] || job.status || '—';
    let line = statusLabel;
    if (job.tracker_reason) {
        const vocab = job.status === 'withdrew' ? _REASON_LABELS_WITHDREW
                    : job.status === 'rejected' ? _REASON_LABELS_REJECTED : {};
        const r = vocab[job.tracker_reason] || job.tracker_reason;
        line += ' · ' + r;
    }
    if (job.status_updated_date) {
        line += ' · Updated ' + job.status_updated_date.slice(0, 10);
    }
    parts.push(`<div class="detail-row"><span class="detail-label">Tracker history</span><span class="detail-value">${esc(line)}</span></div>`);
    if (job.tracker_notes) {
        parts.push(`<div class="detail-row"><span class="detail-label">Notes</span><span class="detail-value" style="white-space:pre-wrap">${esc(job.tracker_notes)}</span></div>`);
    }
    return parts.join('');
}

function gapFitDetailHtml(gapFitData) {
    if (!gapFitData) return '';
    var gf = typeof gapFitData === 'string' ? JSON.parse(gapFitData) : gapFitData;
    var html = '<div class="gapfit-breakdown">';
    html += '<div class="gapfit-header"><span class="fit-badge ' + fitClass(gf.gap_fit_score) + '">' + gf.gap_fit_score + ' — ' + gf.gap_fit_label + '</span></div>';
    if (gf.strong_matches && gf.strong_matches.length) {
        html += '<div class="gapfit-section"><strong>Strong matches:</strong><ul>' + gf.strong_matches.map(m => '<li class="gf-strong">' + esc(m) + '</li>').join('') + '</ul></div>';
    }
    if (gf.matches && gf.matches.length) {
        html += '<div class="gapfit-section"><strong>Matches:</strong><ul>' + gf.matches.map(m => '<li class="gf-match">' + esc(m) + '</li>').join('') + '</ul></div>';
    }
    if (gf.partial_matches && gf.partial_matches.length) {
        html += '<div class="gapfit-section"><strong>Partial:</strong><ul>' + gf.partial_matches.map(m => '<li class="gf-partial">' + esc(m) + '</li>').join('') + '</ul></div>';
    }
    if (gf.gaps && gf.gaps.length) {
        html += '<div class="gapfit-section"><strong>Gaps:</strong><ul>' + gf.gaps.map(m => '<li class="gf-gap">' + esc(m) + '</li>').join('') + '</ul></div>';
    }
    if (gf.stretches && gf.stretches.length) {
        html += '<div class="gapfit-section"><strong>Stretches:</strong><ul>' + gf.stretches.map(m => '<li class="gf-stretch">' + esc(m) + '</li>').join('') + '</ul></div>';
    }
    html += '</div>';
    return html;
}

function locationTierHtml(tier, location) {
    var labels = {
        tier1: '<span class="loc-tier loc-tier1" title="Local / Remote">&#x1F4CD;</span>',
        tier2: '<span class="loc-tier loc-tier2" title="Relocation">&#x1F4CD;</span>',
        us_other: '<span class="loc-tier loc-us" title="Other US">&#x1F4CD;</span>',
        intl_ok: '<span class="loc-tier loc-intl-ok" title="Developed Intl">&#x1F4CD;</span>',
        intl_other: '<span class="loc-tier loc-intl-other" title="Non-preferred Intl">&#x1F4CD;</span>',
        tier3: '<span class="loc-tier loc-tier3" title="Excluded">&#x1F4CD;</span>',
        unknown: ''
    };
    return (labels[tier] || '') + ' ' + esc(location || '\u2014');
}

/* ── Recency helpers ── */

function parseDate(dateStr) {
    if (!dateStr) return null;
    // Handle both "YYYY-MM-DD" and full ISO timestamps like "2026-03-30T09:17:56-04:00"
    if (dateStr.length === 10) return new Date(dateStr + 'T00:00:00');
    return new Date(dateStr);
}

function daysSince(dateStr) {
    var d = parseDate(dateStr);
    if (!d || isNaN(d.getTime())) return -1;
    return Math.floor((new Date() - d) / 86400000);
}

function relativeTime(dateStr) {
    var diff = daysSince(dateStr);
    if (diff < 0) return '—';
    if (diff <= 0) return 'Today';
    if (diff === 1) return 'Yesterday';
    if (diff <= 6) return diff + ' days ago';
    if (diff <= 13) return '1 week ago';
    if (diff <= 27) return Math.floor(diff / 7) + ' weeks ago';
    var months = Math.floor(diff / 30);
    return months + ' month' + (months !== 1 ? 's' : '') + ' ago';
}

function recencyClass(dateStr) {
    var diff = daysSince(dateStr);
    if (diff < 0) return 'recency-old';
    if (diff <= 0) return 'recency-today';
    if (diff <= 3) return 'recency-recent';
    if (diff <= 7) return 'recency-week';
    return 'recency-old';
}

function isNewToday(firstSeenDate) {
    if (!firstSeenDate) return false;
    var today = new Date().toISOString().slice(0, 10);
    return firstSeenDate === today;
}

let newTodayActive = false;
let closingSoonActive = false;
let freshPostingsActive = false;
let climateTechActive = false;
let consultingActive = false;

function toggleNewToday() {
    newTodayActive = !newTodayActive;
    closingSoonActive = false;
    freshPostingsActive = false;
    _syncQuickFilters();
}

function toggleClosingSoon() {
    closingSoonActive = !closingSoonActive;
    newTodayActive = false;
    freshPostingsActive = false;
    _syncQuickFilters();
}

function toggleFreshPostings() {
    freshPostingsActive = !freshPostingsActive;
    newTodayActive = false;
    closingSoonActive = false;
    _syncQuickFilters();
}

function toggleShowExpired() {
    showExpiredActive = !showExpiredActive;
    _syncQuickFilters();
}

function toggleClimateTech() {
    climateTechActive = !climateTechActive;
    // Category filter is single-valued — toggling Climate Tech clears Consulting
    if (climateTechActive) consultingActive = false;
    _syncQuickFilters();
}

function toggleConsulting() {
    consultingActive = !consultingActive;
    if (consultingActive) climateTechActive = false;
    _syncQuickFilters();
}

function _syncQuickFilters() {
    var d1 = document.getElementById('newTodayBtn');
    var m1 = document.getElementById('mNewTodayBtn');
    var d2 = document.getElementById('closingSoonBtn');
    var d3 = document.getElementById('freshPostingsBtn');
    var d4 = document.getElementById('showExpiredBtn');
    var d5 = document.getElementById('climateTechBtn');
    var d6 = document.getElementById('consultingBtn');
    if (d1) d1.classList.toggle('active', newTodayActive);
    if (m1) m1.classList.toggle('active', newTodayActive);
    if (d2) d2.classList.toggle('active', closingSoonActive);
    if (d3) d3.classList.toggle('active', freshPostingsActive);
    if (d4) d4.classList.toggle('active', showExpiredActive);
    if (d5) d5.classList.toggle('active', climateTechActive);
    if (d6) d6.classList.toggle('active', consultingActive);
    currentPage = 1;
    mobileShown = 0;
    mobileAllJobs = [];
    loadJobs();
}

function urgencyHtml(j) {
    // If expired with a removal reason, show that prominently
    if (j.status === 'expired' && j.expired_reason && j.expired_reason.indexOf('posting') >= 0) {
        return '<span class="urgency-dot stale"></span><span class="urgency-text stale">\u26A0\uFE0F Posting removed</span>';
    }
    if (j.status === 'expired') {
        return '<span class="urgency-dot stale"></span><span class="urgency-text stale">Expired</span>';
    }
    // If there's an explicit deadline, show that
    if (j.deadline_date && j.urgency && j.urgency !== 'open') {
        var days = j.days_remaining;
        if (typeof days === 'undefined' || days === null) {
            var dl = new Date(j.deadline_date + 'T00:00:00');
            var now = new Date(); now.setHours(0,0,0,0);
            days = Math.round((dl - now) / 86400000);
        }
        if (j.urgency === 'expired') {
            return '<span class="urgency-dot stale"></span><span class="urgency-text stale">Expired</span>';
        }
        if (j.urgency === 'critical') {
            return '<span class="urgency-dot critical"></span><span class="urgency-text critical">Closes in ' + days + 'd!</span>';
        }
        if (j.urgency === 'urgent') {
            return '<span class="urgency-dot urgent"></span><span class="urgency-text urgent">Closes in ' + days + 'd</span>';
        }
        if (j.urgency === 'upcoming') {
            return '<span class="urgency-dot upcoming"></span><span class="urgency-text upcoming">Closes ' + j.deadline_date + '</span>';
        }
    }
    // Fallback to staleness
    var s = j.staleness || 'old';
    var pd = j.posted_date || j.first_seen_date;
    var daysAgo = pd ? daysSince(pd) : -1;
    var label;
    if (daysAgo < 0) {
        // Unparseable date — don't render "-1d ago"
        label = 'Posted recently';
    } else if (daysAgo === 0) {
        label = 'Posted today';
    } else if (daysAgo === 1) {
        label = 'Posted 1d ago';
    } else {
        label = 'Posted ' + daysAgo + 'd ago';
    }
    return '<span class="urgency-dot ' + s + '"></span><span class="urgency-text ' + s + '">' + label + '</span>';
}

function sourcesBadgeHtml(j) {
    if (!j.found_on_sources || !j.found_on_sources.includes(',')) return '';
    var sources = j.found_on_sources.split(', ');
    var altUrls = [];
    try { altUrls = j.alt_urls ? JSON.parse(j.alt_urls) : []; } catch(e) {}
    var tooltip = '📡 Found on: ' + sources.join(', ');
    var links = '<div class="multi-source-tooltip"><strong>📡 Found on ' + sources.length + ' sources:</strong>';
    sources.forEach(function(s, i) {
        var url = (i === 0 && j.url) ? j.url : (altUrls[i - 1] || '');
        if (url) {
            links += '<br><a href="' + esc(url) + '" target="_blank">' + esc(s) + '</a>';
        } else {
            links += '<br>' + esc(s);
        }
    });
    links += '</div>';
    return '<span class="multi-source-badge" title="' + esc(tooltip) + '">' + sources.length + ' sources' + links + '</span>';
}

function fmtSalary(min, max) {
    if (!min && !max) return '<span style="color:#9ca3af">—</span>';
    const fmtK = v => '$' + Math.round(v / 1000) + 'K';
    if (min && max && min !== max) return fmtK(min) + '–' + fmtK(max);
    return fmtK(max || min);
}

function renderJobs(jobs) {
    const tbody = document.getElementById('jobsBody');
    if (!jobs.length) {
        tbody.innerHTML = '<tr><td colspan="11" class="loading">No jobs match your filters</td></tr>';
        return;
    }
    tbody.innerHTML = jobs.map(j => {
        const postedDate = j.posted_date || j.first_seen_date;
        const rc = recencyClass(postedDate);
        const isExpired = j.status === 'expired';
        const newBadge = isNewToday(j.first_seen_date) ? '<span class="new-badge">NEW</span>' : '';
        const expiredBadge = isExpired ? '<span class="expired-badge">EXPIRED</span>' : '';
        const rowClass = isExpired ? ' class="row-expired"' : (isNewToday(j.first_seen_date) ? ' class="row-new-today"' : '');
        const cs = combinedScore(j.score, j.gap_fit_score);
        return `
        <tr${rowClass}>
            <td><span class="score-badge score-combined">${cs}</span></td>
            <td><span class="score-badge ${scoreClass(j.score)}">${j.score}</span></td>
            <td><span class="fit-badge ${fitClass(j.gap_fit_score)}">${j.gap_fit_score != null ? j.gap_fit_score : '—'}</span></td>
            <td><a href="#" class="job-title-link${isExpired ? ' expired-title' : ''}" data-id="${j.job_id}">${esc(j.title)}</a>${expiredBadge}${newBadge}${scopeBadgeHtml(j.scope_type)}</td>
            <td><a href="#" class="company-name-link" onclick="openCompanyDetail('${esc(j.company)}'); return false">${esc(j.company)}</a>${j.former_employer ? ' <span class="former-employer-badge">🔄 Former</span>' : ''}</td>
            <td>${locationTierHtml(j.location_tier, j.location)}</td>
            <td class="num">${fmtSalary(j.salary_min, j.salary_max)}</td>
            <td><span class="platform-badge platform-${j.source === 'google_jobs' ? 'none' : j.source}">${esc(j.source)}</span>${sourcesBadgeHtml(j)}</td>
            <td class="urgency-cell">${urgencyHtml(j)}</td>
            <td class="mono">${j.first_seen_date || '—'}</td>
            <td><span class="status-badge status-${j.status}">${j.status}</span></td>
            <td>
                ${j.url ? (j.status === 'expired' && j.expired_reason && j.expired_reason.indexOf('posting') >= 0
                    ? `<span class="apply-btn" style="opacity:0.4;text-decoration:line-through;cursor:default">Removed</span>`
                    : `<a href="${j.url}" target="_blank" class="apply-btn">Open</a>`) : '—'}
                <select class="status-select-inline" data-id="${j.job_id}" onchange="updateStatusInline(this)">
                    ${['new','saved','applied','screening','interviewing','offer','accepted','withdrew','rejected','monitoring','not_interested','skipped'].map(s =>
                        `<option value="${s}" ${s === j.status ? 'selected' : ''}>${s}</option>`
                    ).join('')}
                </select>
            </td>
        </tr>`;
    }).join('');

    tbody.querySelectorAll('.job-title-link').forEach(a => {
        a.addEventListener('click', e => {
            e.preventDefault();
            openJobDetail(a.dataset.id);
        });
    });
}

function renderPagination(page, pages, total) {
    ['pagination', 'paginationBottom'].forEach(id => {
        const el = document.getElementById(id);
        if (!el || pages <= 1) { if (el) el.innerHTML = ''; return; }

        let html = '';
        html += `<button class="page-btn" ${page <= 1 ? 'disabled' : ''} onclick="goPage(${page - 1})">&laquo;</button>`;

        const start = Math.max(1, page - 2);
        const end = Math.min(pages, page + 2);

        if (start > 1) {
            html += `<button class="page-btn" onclick="goPage(1)">1</button>`;
            if (start > 2) html += `<span style="padding:0 4px;color:#9ca3af">...</span>`;
        }

        for (let i = start; i <= end; i++) {
            html += `<button class="page-btn ${i === page ? 'active' : ''}" onclick="goPage(${i})">${i}</button>`;
        }

        if (end < pages) {
            if (end < pages - 1) html += `<span style="padding:0 4px;color:#9ca3af">...</span>`;
            html += `<button class="page-btn" onclick="goPage(${pages})">${pages}</button>`;
        }

        html += `<button class="page-btn" ${page >= pages ? 'disabled' : ''} onclick="goPage(${page + 1})">&raquo;</button>`;
        el.innerHTML = html;
    });
}

function goPage(p) {
    currentPage = p;
    loadJobs();
    window.scrollTo({ top: 0, behavior: 'smooth' });
}

// Reason vocabularies — populated lazily from /api/tracker/taxonomy
let _trackerTaxonomy = null;
async function _ensureTaxonomy() {
    if (_trackerTaxonomy) return _trackerTaxonomy;
    const r = await fetch('/api/tracker/taxonomy');
    _trackerTaxonomy = await r.json();
    return _trackerTaxonomy;
}

const REASON_REQUIRED_STATUSES = new Set(['withdrew', 'rejected']);

async function _promptForReason(status) {
    const tax = await _ensureTaxonomy();
    const vocab = (tax.reasons || {})[status] || {};
    const codes = Object.keys(vocab);
    if (codes.length === 0) return { ok: true };
    const promptMsg = `Why ${status === 'withdrew' ? 'are you withdrawing' : 'was this rejected'}?\n\n` +
        codes.map((k, i) => `${i + 1}. ${vocab[k]}`).join('\n') +
        `\n\nEnter number (1-${codes.length}):`;
    const choice = window.prompt(promptMsg);
    if (!choice) return { ok: false };
    const idx = parseInt(choice, 10) - 1;
    if (isNaN(idx) || idx < 0 || idx >= codes.length) {
        alert('Invalid choice — status not changed');
        return { ok: false };
    }
    const notes = window.prompt('Notes (optional, press Enter to skip):') || '';
    return { ok: true, reason: codes[idx], notes };
}

async function updateStatusInline(sel) {
    const jobId = sel.dataset.id;
    const status = sel.value;
    if (status === 'new') return; // Can't set back to new via API
    let body = { status };
    if (REASON_REQUIRED_STATUSES.has(status)) {
        const r = await _promptForReason(status);
        if (!r.ok) { sel.value = sel.dataset.prev || 'new'; return; }
        body.reason = r.reason;
        body.notes = r.notes;
    }
    const resp = await fetch(`/jobs/${jobId}/status`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
    });
    if (!resp.ok) { sel.value = sel.dataset.prev || 'new'; return; }
    sel.dataset.prev = status;
    const row = sel.closest('tr');
    const badge = row && row.querySelector('.status-badge');
    if (badge) {
        badge.className = 'status-badge status-' + status;
        badge.textContent = status;
    }
}

/* ── Modal ── */

function initModal() {
    const overlay = document.getElementById('jobModal');
    const closeBtn = document.getElementById('modalClose');
    if (!overlay || !closeBtn) return;

    closeBtn.addEventListener('click', () => overlay.classList.remove('open'));
    overlay.addEventListener('click', e => {
        if (e.target === overlay) overlay.classList.remove('open');
    });
    document.addEventListener('keydown', e => {
        if (e.key === 'Escape') overlay.classList.remove('open');
    });
}

function openJobDetail(jobId) {
    fetch(`/jobs/${jobId}`)
        .then(r => r.json())
        .then(job => {
            document.getElementById('modalTitle').textContent = job.title;
            const intel = job.company_intel;
            let intelHtml = '';
            if (intel) {
                const parts = [];
                if (intel.funding_stage) parts.push(intel.funding_stage);
                if (intel.employee_count) parts.push(intel.employee_count + ' employees');
                if (intel.headquarters) parts.push(intel.headquarters);
                if (intel.valuation_or_market_cap) parts.push(intel.valuation_or_market_cap);
                if (parts.length) {
                    intelHtml = `<div class="detail-row"><span class="detail-label">Intel</span><span class="detail-value">${esc(parts.join(' | '))}</span></div>`;
                }
            }

            document.getElementById('modalBody').innerHTML = `
                <div class="detail-row">
                    <span class="detail-label">Company</span>
                    <span class="detail-value"><strong>${esc(job.company)}</strong>${job.former_employer ? ' <span class="former-employer-badge">🔄 Former employer — insider knowledge of operations, culture &amp; systems</span>' : ''}</span>
                </div>
                <div class="detail-row">
                    <span class="detail-label">Score</span>
                    <span class="detail-value"><span class="score-badge ${scoreClass(job.score)}">${job.score}</span></span>
                </div>
                <div class="detail-row">
                    <span class="detail-label">Fit</span>
                    <span class="detail-value"><span class="fit-badge ${fitClass(job.gap_fit_score)}">${job.gap_fit_score != null ? job.gap_fit_score + ' — ' + fitLabel(job.gap_fit_score) : '—'}</span></span>
                </div>
                <div class="detail-row">
                    <span class="detail-label">Combined</span>
                    <span class="detail-value"><span class="score-badge score-combined">${combinedScore(job.score, job.gap_fit_score)}</span> <span style="color:var(--text-muted);font-size:12px">(60% rank + 40% fit)</span></span>
                </div>
                ${job.scope_type && job.scope_type !== 'unknown' ? `<div class="detail-row">
                    <span class="detail-label">Scope</span>
                    <span class="detail-value">${scopeBadgeHtml(job.scope_type)} <span style="color:var(--text-muted);font-size:12px">${job.scope_confidence ? '(' + Math.round(job.scope_confidence * 100) + '% confidence)' : ''}</span></span>
                </div>` : ''}
                <div class="detail-row">
                    <span class="detail-label">Location</span>
                    <span class="detail-value">${locationTierHtml(job.location_tier, job.location)}</span>
                </div>
                <div class="detail-row">
                    <span class="detail-label">Salary</span>
                    <span class="detail-value">${fmtSalary(job.salary_min, job.salary_max)}</span>
                </div>
                <div class="detail-row">
                    <span class="detail-label">Source</span>
                    <span class="detail-value">${esc(job.source)}</span>
                </div>
                <div class="detail-row">
                    <span class="detail-label">Found</span>
                    <span class="detail-value">${job.first_seen_date || '—'}</span>
                </div>
                ${intelHtml}
                <div class="detail-row">
                    <span class="detail-label">Status</span>
                    <span class="detail-value">
                        <select class="status-select" onchange="updateStatusFromModal('${job.job_id}', this.value)">
                            ${['new','saved','applied','screening','interviewing','offer','accepted','withdrew','rejected','monitoring','not_interested','skipped'].map(s =>
                                `<option value="${s}" ${s === (job.status || 'new') ? 'selected' : ''}>${s}</option>`
                            ).join('')}
                        </select>
                    </span>
                </div>
                ${trackerHistoryHtml(job)}
                ${job.url ? `<div class="detail-row"><span class="detail-label">Link</span><span class="detail-value">${
                    job.status === 'expired' && job.expired_reason && job.expired_reason.indexOf('posting') >= 0
                        ? '<span style="color:var(--danger)">\u26A0\uFE0F Posting no longer available</span>'
                        : '<a href="' + job.url + '" target="_blank" class="btn-link">Open Listing &rarr;</a>'
                }</span></div>` : ''}
                <div id="salaryIntelSection"></div>
                ${job.gap_fit_data ? '<details class="gapfit-details"><summary>Gap-Fit Breakdown</summary>' + gapFitDetailHtml(job.gap_fit_data) + '</details>' : ''}
                <div class="job-description">${sanitizeHtml(job.description || 'No description available.')}</div>
            `;

            document.getElementById('jobModal').classList.add('open');

            // Load salary intel for this job
            fetch('/api/salary-brief/' + jobId)
                .then(function(r) { return r.json(); })
                .then(function(brief) {
                    var el = document.getElementById('salaryIntelSection');
                    if (!el) return;
                    var html = '<div style="background:#f8f9fa;border-radius:8px;padding:12px;margin:12px 0">';
                    html += '<div style="font-weight:600;font-size:13px;margin-bottom:6px">Salary Intel</div>';
                    if (brief.has_salary) {
                        var ind = brief.indicator === 'green' ? '&#x1f7e2;' : brief.indicator === 'red' ? '&#x1f534;' : '&#x1f7e1;';
                        html += '<div style="font-size:13px">' + ind + ' This role pays ' + fmtSalary(brief.job_min, brief.job_max).replace(/<[^>]+>/g,'') + '. ';
                        html += 'Market median: $' + Math.round(brief.market_median_min/1000) + 'K-$' + Math.round(brief.market_median_max/1000) + 'K. ';
                        html += '<strong>' + (brief.comparison === 'above' ? 'Above' : brief.comparison === 'below' ? 'Below' : 'At') + ' market.</strong></div>';
                    } else {
                        html += '<div style="font-size:13px">No salary listed. Market rate for similar roles: $' + Math.round((brief.suggested_range_min||0)/1000) + 'K-$' + Math.round((brief.suggested_range_max||0)/1000) + 'K</div>';
                    }
                    if (brief.company_vs_market !== null && brief.company_vs_market !== undefined) {
                        var dir = brief.company_vs_market > 5 ? 'above' : brief.company_vs_market < -5 ? 'below' : 'at';
                        html += '<div style="font-size:12px;color:#666;margin-top:4px">' + esc(brief.domain || '') + ' | Company pays ' + (brief.company_vs_market > 0 ? '+' : '') + Math.round(brief.company_vs_market) + '% vs market</div>';
                    }
                    html += '</div>';
                    el.innerHTML = html;
                })
                .catch(function() {});
        });
}

function openCompanyDetail(companyName) {
    fetch(`/api/company/${encodeURIComponent(companyName)}`)
        .then(r => r.json())
        .then(data => {
            const intel = data.intel || {};
            const jobs = data.jobs || [];

            document.getElementById('modalTitle').textContent = companyName;

            // Build intel section
            let intelRows = '';
            if (intel.funding_stage) intelRows += `<div class="detail-row"><span class="detail-label">Funding</span><span class="detail-value">${esc(intel.funding_stage)}</span></div>`;
            if (intel.employee_count) intelRows += `<div class="detail-row"><span class="detail-label">Headcount</span><span class="detail-value">${esc(String(intel.employee_count))}</span></div>`;
            if (intel.headquarters) intelRows += `<div class="detail-row"><span class="detail-label">HQ</span><span class="detail-value">${esc(intel.headquarters)}</span></div>`;
            if (intel.valuation_or_market_cap) intelRows += `<div class="detail-row"><span class="detail-label">Valuation</span><span class="detail-value">${esc(intel.valuation_or_market_cap)}</span></div>`;
            if (intel.category) intelRows += `<div class="detail-row"><span class="detail-label">Category</span><span class="detail-value">${esc(intel.category)}</span></div>`;
            if (intel.recent_context) intelRows += `<div class="detail-row"><span class="detail-label">Context</span><span class="detail-value" style="white-space:pre-wrap">${esc(intel.recent_context)}</span></div>`;
            if (intel.is_stealth) intelRows += `<div class="detail-row"><span class="detail-label">⚠️ Stealth</span><span class="detail-value">${esc(intel.stealth_note)}</span></div>`;

            // Build jobs table
            let jobsHtml = '';
            if (jobs.length) {
                jobsHtml = '<div style="margin-top:16px"><strong style="font-size:14px">Open Roles (' + jobs.length + ')</strong>';
                jobsHtml += '<div style="margin-top:8px;max-height:300px;overflow-y:auto">';
                jobs.forEach(j => {
                    const sc = j.score != null ? `<span class="score-badge ${scoreClass(j.score)}" style="font-size:11px">${j.score}</span> ` : '';
                    const loc = j.location ? `<span style="color:var(--text-muted);font-size:12px;margin-left:6px">${esc(j.location.substring(0, 40))}</span>` : '';
                    jobsHtml += `<div style="padding:6px 0;border-bottom:1px solid var(--border);cursor:pointer" onclick="openJobDetail('${j.job_id}')">${sc}<span style="font-size:13px">${esc(j.title)}</span>${loc}</div>`;
                });
                jobsHtml += '</div></div>';
            } else {
                jobsHtml = '<div style="margin-top:16px;color:var(--text-muted)">No open roles found.</div>';
            }

            document.getElementById('modalBody').innerHTML = `
                ${intelRows || '<div class="detail-row"><span class="detail-label">Intel</span><span class="detail-value" style="color:var(--text-muted)">No company intel available</span></div>'}
                ${jobsHtml}
            `;

            document.getElementById('jobModal').classList.add('open');
        })
        .catch(err => {
            console.error('Failed to load company detail:', err);
        });
}

async function updateStatusFromModal(jobId, status) {
    if (status === 'new') return;
    let body = { status };
    if (REASON_REQUIRED_STATUSES.has(status)) {
        const r = await _promptForReason(status);
        if (!r.ok) return;
        body.reason = r.reason;
        body.notes = r.notes;
    }
    const resp = await fetch(`/jobs/${jobId}/status`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
    });
    if (resp.ok) {
        // Refresh modal so the status-history line updates
        openJobDetail(jobId);
    } else {
        alert('Failed to update status');
    }
}

/* ── Kanban Drag & Drop ── */

let draggedJobId = null;

function handleDragStart(event) {
    draggedJobId = event.target.dataset.jobId;
    event.target.style.opacity = '0.5';
    event.dataTransfer.effectAllowed = 'move';
    event.dataTransfer.setData('text/plain', draggedJobId);
}

function handleDrop(event, newStatus) {
    event.preventDefault();
    const container = event.currentTarget;
    container.classList.remove('drag-over');

    const jobId = event.dataTransfer.getData('text/plain') || draggedJobId;
    if (!jobId) return;

    // Optimistic: move the card
    const card = document.querySelector(`.kanban-card[data-job-id="${jobId}"]`);
    if (card) {
        card.style.opacity = '1';
        container.appendChild(card);

        // Remove "drag jobs here" placeholder if present
        const empty = container.querySelector('.kanban-empty');
        if (empty) empty.remove();
    }

    // Update counts
    updateKanbanCounts();

    // Persist
    fetch(`/jobs/${jobId}/status`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ status: newStatus })
    }).catch(() => {
        // On error, reload
        window.location.reload();
    });

    draggedJobId = null;
}

function updateKanbanCounts() {
    document.querySelectorAll('.kanban-column').forEach(col => {
        const cards = col.querySelectorAll('.kanban-card').length;
        const count = col.querySelector('.kanban-count');
        if (count) count.textContent = cards;
    });
}

// Reset opacity on dragend
document.addEventListener('dragend', e => {
    if (e.target.classList && e.target.classList.contains('kanban-card')) {
        e.target.style.opacity = '1';
    }
});

/* ── Utility ── */

function esc(str) {
    if (!str) return '';
    const d = document.createElement('div');
    d.textContent = str;
    return d.innerHTML;
}

function sanitizeHtml(str) {
    if (!str) return '';
    var tmp = document.createElement('div');
    tmp.innerHTML = str;
    // Remove dangerous elements
    tmp.querySelectorAll('script,iframe,object,embed,form,input,link,style,meta').forEach(function(el) { el.remove(); });
    // Remove event handler attributes from all elements
    tmp.querySelectorAll('*').forEach(function(el) {
        Array.from(el.attributes).forEach(function(attr) {
            if (attr.name.startsWith('on') || attr.name === 'href' && attr.value.trim().toLowerCase().startsWith('javascript:')) {
                el.removeAttribute(attr.name);
            }
        });
    });
    return tmp.innerHTML;
}
