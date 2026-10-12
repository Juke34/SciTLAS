/**
 * WhereToPublish - Journal Selection Tool
 *
 * Loads data from data/db.json (multi-source journal database).
 */

// Configuration: Number of bins for APC histogram
const APC_HISTOGRAM_BINS = 16;

// Configuration: Breakpoint for disabling FixedHeader on small screens
const FIXEDHEADER_BREAKPOINT = 768;

// Generate APC bins array based on the number of bins
function generateApcBins(numBins, maxApc = 5000) {
    const bins = [];
    const step = maxApc / numBins;
    for (let i = 0; i <= numBins; i++) {
        bins.push(Math.round(i * step));
    }
    return bins;
}

// Column definitions for the table — built dynamically from _frontend_config
let COLUMN_ORDER = [];
let COLUMN_DEFS = {};
let MANDATORY_HEADERS = new Set();
let DEFAULT_VISIBLE_HEADERS = new Set();
let FIELD_MAP = [];

function buildColumnConfig(frontendConfig) {
    if (!frontendConfig || !frontendConfig.columns) return;
    const columns = frontendConfig.columns;
    COLUMN_ORDER = columns.map(c => c.display);
    COLUMN_DEFS = {};
    MANDATORY_HEADERS = new Set();
    DEFAULT_VISIBLE_HEADERS = new Set();
    FIELD_MAP = [];
    columns.forEach((c, i) => {
        COLUMN_DEFS[i] = c.tooltip;
        FIELD_MAP.push(c.field);
        if (c.mandatory) MANDATORY_HEADERS.add(c.display);
        if (c.default_visible) DEFAULT_VISIBLE_HEADERS.add(c.display);
    });
}

// Active field sources for the FIELD column toggle.
let activeFieldSources = new Set();

// Active data sources for the source toggle buttons.
let activeSources = new Set();

// Per-column source filter: { columnIndex: Set of source names }
// If a column is NOT in this map, it uses global activeSources.
let perColumnSourceFilters = {};

// Sources that are globally disabled but re-enabled in one or more columns.
let partiallyActiveSources = new Set();

function formatSourceName(source) {
    return source
        .replace(/[_-]+/g, ' ')
        .replace(/\b\w/g, letter => letter.toUpperCase());
}

function getFieldSourceKeys(journals) {
    const sources = new Set();
    journals.forEach(function (journal) {
        const fieldData = journal && journal.field;
        if (fieldData && typeof fieldData === 'object' && !Array.isArray(fieldData)) {
            Object.keys(fieldData).forEach(function (source) {
                if (fieldData[source] != null && fieldData[source] !== '') {
                    sources.add(source);
                }
            });
        }
    });
    return Array.from(sources).sort();
}

/**
 * Get all unique data sources across all fields of all journals.
 * Scans every column, not just FIELD.
 */
function getAllSourceKeys(journals) {
    const sources = new Set();
    journals.forEach(function (journal) {
        for (const key of Object.keys(journal)) {
            const val = journal[key];
            if (val && typeof val === 'object' && !Array.isArray(val)) {
                for (const src of Object.keys(val)) {
                    if (val[src] != null && val[src] !== '') {
                        sources.add(src);
                    }
                }
            }
        }
    });
    return Array.from(sources).sort();
}

// Register a ColumnControl content type so the FIELD source filter matches the
// look, positioning, and keyboard behavior of the native dropdown controls.
// Module-level placeholder for column source filter — will be set inside ready callback.
let registerColumnSourceFilterControl = function() {};

// CheckList instances for each columnSourceFilter dropdown, keyed by column index.
let columnSourceFilterCheckLists = {};

// Canonical publisher_type labels — sources use inconsistent casing
// ("for-profit" vs "For-profit", "university press" vs "University Press").
// Normalizing to one canonical form per value makes the ColumnControl
// searchList filter (case-sensitive exact match) work across all sources.
const PUBLISHER_TYPE_CANONICAL = {
    'for-profit': 'For-profit',
    'non-profit': 'Non-profit',
    'predatory for-profit': 'Predatory For-profit',
    'university press': 'University Press'
};

function normalizePublisherType(value) {
    if (!value) return value;
    return PUBLISHER_TYPE_CANONICAL[String(value).toLowerCase()] || value;
}

/**
 * Convert the db.json journal structure to a flat array row for DataTables.
 * Produces resolved values (for sorting/searching) and all source entries
 * (for rendering — filtered at render time by getVisibleSourceData).
 */
function journalToRow(journal, activeSources, perColumnFilters) {
    const row = [];
    row.__sourceData = []; // Store all source values for multi-source columns

    for (let i = 0; i < FIELD_MAP.length; i++) {
        const jsonField = FIELD_MAP[i];
        const fieldData = journal[jsonField];

        // Build all source entries (for rendering — filtered later at render time)
        let allEntries;
        if (Array.isArray(fieldData)) {
            allEntries = [{source: '', value: fieldData.join(', ')}];
        } else if (typeof fieldData === 'string') {
            allEntries = [{source: '', value: fieldData}];
        } else if (fieldData && typeof fieldData === 'object') {
            allEntries = Object.keys(fieldData)
                .filter(k => fieldData[k] != null && fieldData[k] !== '')
                .map(k => {
                    const v = fieldData[k];
                    // Manual override: {value: ..., date: ...} — unwrap the value, keep the date
                    if (v && typeof v === 'object' && 'value' in v && 'date' in v) {
                        return {source: k, value: String(v.value), date: v.date};
                    }
                    return {source: k, value: typeof v === 'string' ? v : String(v)};
                });
        } else {
            allEntries = [];
        }

        // Standardize publisher_type casing across sources (display + filter)
        if (jsonField === 'publisher_type') {
            allEntries = allEntries.map(e => ({...e, value: normalizePublisherType(e.value)}));
        }
        row.__sourceData.push(allEntries);

        // Resolved value: first source from activeSources (for sorting/searching)
        let resolvedValue = '';
        if (allEntries.length > 0) {
            if (i === 1) {
                // FIELD column: use activeFieldSources
                const entry = allEntries.find(e => !e.source || activeFieldSources.has(e.source));
                resolvedValue = entry ? entry.value : '';
            } else {
                // Other columns: use global activeSources, fall back to first available value
                // when no active source has data (prevents all rows from disappearing)
                const entry = allEntries.find(e => !e.source || activeSources.has(e.source));
                resolvedValue = entry ? entry.value : (allEntries[0] ? allEntries[0].value : '');
            }
        }
        row.push(resolvedValue || '');
    }

    // Pre-compute APC bin index for histogram optimization
    const apcValue = row[5] ? String(row[5]).replace(/[^\d]/g, '') : '';
    if (apcValue !== '') {
        const apc = parseInt(apcValue);
        const cachedApcBins = generateApcBins(APC_HISTOGRAM_BINS);
        row.__apcBin = -1;
        for (let i = 0; i < cachedApcBins.length - 1; i++) {
            if (apc >= cachedApcBins[i] && apc <= cachedApcBins[i + 1]) {
                row.__apcBin = i;
                break;
            }
            row.__apcBin = cachedApcBins.length - 2;
        }
    } else {
        row.__apcBin = -2;
    }

    return row;
}

/**
 * Parse db.json data into DataTable-ready format.
 */
function parseDbJson(journals, activeSources, perColumnFilters) {
    console.time('parseDbJson');
    const data = [];
    const fieldSources = getFieldSourceKeys(journals);
    const allDataSources = getAllSourceKeys(journals);

    if (activeFieldSources.size === 0 ||
        Array.from(activeFieldSources).some(source => !fieldSources.includes(source))) {
        activeFieldSources = new Set(fieldSources);
    }

    // If no global sources are set, activate all — so all source values are shown
    if (!activeSources || activeSources.size === 0) {
        for (const src of allDataSources) {
            activeSources.add(src);
        }
    }

    for (let i = 0; i < journals.length; i++) {
        const journal = journals[i];
        if (!journal || !journal.journal) continue;
        const row = journalToRow(journal, activeSources, perColumnFilters);
        // Skip rows that are completely empty (all resolved values are empty)
        const hasData = row.some(function(val, idx) {
            if (idx === row.__sourceData.length - 1) return false;
            return val !== '' && val != null;
        });
        if (hasData) {
            data.push(row);
        }
    }

    console.timeEnd('parseDbJson');
    return {
        data,
        allHeadersText: COLUMN_ORDER,
        defaultVisibleHeaders: DEFAULT_VISIBLE_HEADERS,
        mandatoryHeaders: MANDATORY_HEADERS,
        apcBins: generateApcBins(APC_HISTOGRAM_BINS),
        fieldSources,
        allSources: allDataSources,
        hasCommunityData: false
    };
}

function renderHeaders(headers) {
    const headerRow = $('#journalTable thead tr');
    headerRow.empty();
    headers.forEach(function (headerText, index) {
        const $th = $('<th>');
        const colDef = COLUMN_DEFS[index];
        if (colDef) {
            const $icon = $('<span>').attr('tabindex', '0').text(headerText);
            if (index === 11) {
                const $infoIcon = $('<button>').addClass('modal-trigger info-badge').attr('data-modal', 'impactFactorModal').attr('type', 'button').text('i');
                $icon.append($infoIcon);
            }
            $th.append($icon);
            tippy($icon[0], {
                content: colDef,
                placement: 'bottom',
                arrow: true,
                theme: 'light-border',
                maxWidth: 250,
                appendTo: document.body,
                zIndex: 1000,
                trigger: 'mouseenter focus',
                allowHTML: true,
                aria: { content: 'describedby', expanded: false }
            });
        } else {
            const $label = $('<span>').text(headerText);
            $th.append($label);
        }
        headerRow.append($th);
    });
}

$(document).ready(function () {
    const DATA_SOURCE = 'data/db.json';
    const DEFAULT_DATA_SOURCE = DATA_SOURCE;
    let dataTable;
    let currentDataSource = null;
    let currentDatasetLabel = '';
    let currentMinAPC = '0';
    let currentMaxAPC = '5000';
    let apcSearchRegistered = false;
    let currentPublisherTypeFilter = 'all';
    let currentBusinessModelFilter = 'all';
    let currentValueMode = 'auto';
    let activeSources = new Set();
    let lastHistogramSnapshot = null;
    let cachedApcBins = generateApcBins(APC_HISTOGRAM_BINS);
    let searchDebounceTimer = null;
    let fixedHeaderResizeHandler = null;
    let allSourcesForToggles = [];
    let cachedJournals = null;

    // Sync all columnSourceFilter dropdown checkboxes with activeSources.
    // Must be inside ready callback to close over the local activeSources.
    function syncColumnSourceFilterCheckboxes() {
        for (const colKey of Object.keys(columnSourceFilterCheckLists)) {
            var cl = columnSourceFilterCheckLists[colKey];
            if (!cl) continue;
            var btns = cl._s.buttons;
            for (var i = 0; i < btns.length; i++) {
                btns[i].active(activeSources.has(btns[i].value()));
            }
            cl._updateCount();
        }
    }

    // Refresh DataTable data when activeSources changes.
    // Re-parses cached journals and updates the table in-place (fast, no network/DOM rebuild).
    function refreshTableData() {
        if (!dataTable || !cachedJournals) return;
        console.time('refreshTableData');
        var tableData = parseDbJson(cachedJournals, activeSources, perColumnSourceFilters).data;
        dataTable.clear();
        dataTable.rows.add(tableData);
        // Keep active search filters (global search + searchList fixed filters)
        // and re-evaluate them against the refreshed data.
        dataTable.draw(true);
        console.timeEnd('refreshTableData');
    }

    // Initialize per-column source filter control (must be done inside ready to capture local scope)
    registerColumnSourceFilterControl = function() {
        const ColumnControl = ($.fn.dataTableExt && $.fn.dataTableExt.ColumnControl) || ($.fn.dataTable && $.fn.dataTable.ColumnControl);
        if (!ColumnControl || !ColumnControl.content || ColumnControl.content.columnSourceFilter) {
            return;
        }
        ColumnControl.content.columnSourceFilter = {
            defaults: {
                className: 'columnSourceFilter',
                search: false,
                select: true,
                sources: [],
                title: 'Filter by source'
            },
            init: function (config) {
                const dt = this.dt();
                const colIndex = this.idx();
                const checkList = new ColumnControl.CheckList(dt, this, {
                    search: config.search,
                    select: config.select
                })
                    .title(config.title)
                    .handler(function (e, btn, buttons, redraw) {
                        if (btn) {
                            btn.active(!btn.active());
                        }
                        const values = checkList.values();
                        // Get the column index from the host (ColumnControl content object)
                        var colIndex = checkList._s.host.idx();

                        if (colIndex >= 0) {
                            // For FIELD column: determine partial state BEFORE updating activeFieldSources
                            const oldActiveField = activeFieldSources ? new Set(activeFieldSources) : new Set(config.sources);
                            if (values.length === 0) {
                                // Empty Set means "show nothing" (not "use default")
                                perColumnSourceFilters[colIndex] = new Set();
                            } else {
                                perColumnSourceFilters[colIndex] = new Set(values);
                            }
                            // FIELD column also syncs activeFieldSources for backwards compat
                            if (colIndex === 1) {
                                activeFieldSources = values.length ? new Set(values) : new Set();
                            }
                            // Update partial state tracking
                            updatePartialStateOnFilterChange(oldActiveField);
                            if (redraw) {
                                dt.rows().invalidate('data').draw(false);
                            }
                        }
                    });
                checkList.add(config.sources.map(function (source) {
                    return {
                        label: formatSourceName(source),
                        value: source,
                        active: activeSources.has(source)
                    };
                }));
                // Store reference so global toggle can sync checkboxes
                columnSourceFilterCheckLists[colIndex] = checkList;
                // After the DataTable restores its saved state, re-sync the checkboxes
                // with activeSources. The vendor library's stateLoaded handler may have
                // restored stale checkbox state from localStorage, overriding the
                // activeSources-based values set by checkList.add().
                dt.on('stateLoaded', function () {
                    for (const source of config.sources) {
                        var btn = checkList.button(source);
                        if (btn) {
                            btn.active(activeSources.has(source));
                        }
                    }
                    checkList._updateCount();
                });
                return checkList.element();
            }
        };
    };
    // Register the control now that we're inside the ready callback
    registerColumnSourceFilterControl();

    function updatePartialStateOnFilterChange(oldActiveFieldForCol1) {
        partiallyActiveSources.clear();
        for (const colKey of Object.keys(perColumnSourceFilters)) {
            const columnSources = perColumnSourceFilters[colKey];
            if (columnSources instanceof Set) {
                // A source is "partial" if the per-column filter differs from the baseline
                // FIELD column (index 1) baseline is activeFieldSources (or oldActiveFieldForCol1 if provided)
                let baseline;
                if (colKey === '1' && oldActiveFieldForCol1) {
                    baseline = oldActiveFieldForCol1;
                } else if (colKey === '1') {
                    baseline = activeFieldSources;
                } else {
                    baseline = activeSources;
                }
                for (const source of allSourcesForToggles) {
                    const inColumn = columnSources.has(source);
                    const inBaseline = baseline.has(source);
                    if (inColumn !== inBaseline) {
                        partiallyActiveSources.add(source);
                    }
                }
            }
        }
        // Re-render toggle buttons to reflect new partial state
        renderToggleButtonsInline();
    }

    // Re-render toggle buttons inline without full table reload
    function renderToggleButtonsInline() {
        const container = $('#valueModeToggle');
        const currentSources = activeSources;
        for (const source of allSourcesForToggles) {
            const isActive = currentSources.has(source);
            const isPartial = partiallyActiveSources.has(source);
            let $btn = container.find('.data-source-button[data-source="' + source + '"]');
            if ($btn.length === 0) {
                $btn = $('<button>')
                    .addClass('data-source-button')
                    .addClass('source-toggle-button')
                    .attr('data-source', source)
                    .text(formatSourceName(source));
                $btn.on('click', function () {
                    const $this = $(this);
                    const src = $this.attr('data-source');
                    if (currentSources.has(src)) {
                        if (currentSources.size > 1) {
                            currentSources.delete(src);
                            $this.removeClass('active');
                            updatePartialState(allSourcesForToggles, activeSources);
                        }
                    } else {
                        currentSources.add(src);
                        $this.addClass('active');
                        $this.removeClass('partial-active');
                        partiallyActiveSources.delete(src);
                    }
                    // Refresh table data so rows are correctly added/removed based on activeSources
                    refreshTableData();
                    // Sync header dropdown checkboxes with the new activeSources
                    syncColumnSourceFilterCheckboxes();
                });
                container.append($btn);
            }
            $btn.toggleClass('active', isActive)
                .toggleClass('partial-active', isPartial);
        }
    }

    function escapeHtml(value) {
        return String(value || '')
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;')
            .replace(/'/g, '&#39;');
    }

    function getVisibleSourceData(row, columnIndex, perColumnFilters) {
        const sourceData = (row.__sourceData || [])[columnIndex] || [];
        // FIELD column (index 1) uses perColumnSourceFilters when set, otherwise activeFieldSources
        if (columnIndex === 1) {
            const columnSources = perColumnFilters && perColumnFilters[1];
            if (columnSources && columnSources instanceof Set && columnSources.size > 0) {
                return sourceData.filter(function (entry) {
                    return !entry.source || columnSources.has(entry.source);
                });
            }
            return sourceData.filter(function (entry) {
                return !entry.source || activeFieldSources.has(entry.source);
            });
        }
        // Apply per-column filter if one is set for this column
        const columnSources = perColumnFilters && columnIndex !== null && columnIndex !== undefined
            ? (perColumnFilters[columnIndex] !== undefined ? perColumnFilters[columnIndex] : null)
            : null;
        if (columnSources && columnSources instanceof Set) {
            // Empty Set means "show nothing", non-empty Set means filter to those sources
            if (columnSources.size === 0) {
                return [];
            }
            // Per-column filter: only show column sources that are also globally active
            return sourceData.filter(function (entry) {
                if (!entry.source) return true;
                return columnSources.has(entry.source) && activeSources.has(entry.source);
            });
        }
        // No per-column filter: filter by global active sources
        if (activeSources && activeSources.size > 0) {
            return sourceData.filter(function (entry) {
                return !entry.source || activeSources.has(entry.source);
            });
        }
        return sourceData;
    }

    function buildCellDisplay(data, type, row, meta, asLink = false, linkValue = '', perColumnFilters) {
        if (type !== 'display') {
            return data;
        }

        // Special handling for Journal column: show value once with sources as tooltip
        if (meta.col === 0) {
            const displayValue = escapeHtml(data || '');
            if (!displayValue) {
                return '';
            }
            const sourceData = getVisibleSourceData(row, meta.col, perColumnFilters);
            if (sourceData.length === 0) {
                return '';
            }
            const sourceKeys = sourceData.map(e => e.source).filter(Boolean);
            if (sourceKeys.length > 0) {
                const sourcesText = 'Sources: ' + sourceKeys.join(', ');
                return '<span class="journal-source-tooltip" title="' + escapeHtml(sourcesText) + '">' + displayValue + '</span>';
            }
            return displayValue;
        }

        // Render only source lines selected for FIELD.
        const sourceData = getVisibleSourceData(row, meta.col, perColumnFilters);
        if (sourceData.length === 0) {
            if (meta.col === 1) {
                return '';
            }
            // For non-FIELD columns, when no sources are visible, show empty
            return '';
        }

        // Group entries by value: if multiple sources share the same value, show once with combined source prefix
        const valueToSources = {};
        const valueToDates = {};
        for (const entry of sourceData) {
            const val = entry.value || '';
            if (!(val in valueToSources)) {
                valueToSources[val] = [];
                valueToDates[val] = null;
            }
            if (entry.source) {
                valueToSources[val].push(entry.source);
            }
            if (entry.date) {
                valueToDates[val] = entry.date;
            }
        }

        let html = '';
        const entriesByGroup = [];
        for (const val of Object.keys(valueToSources)) {
            const sources = valueToSources[val];
            entriesByGroup.push({ value: val, sources: sources, date: valueToDates[val] });
        }

        for (let g = 0; g < entriesByGroup.length; g++) {
            const group = entriesByGroup[g];
            const safeVal = escapeHtml(group.value);
            let sourcePrefix = '';
            if (group.sources.length > 0) {
                if (group.sources.length === 1) {
                    sourcePrefix = '<span class="source-label">' + escapeHtml(formatSourceName(group.sources[0])) + ':</span> ';
                } else {
                    sourcePrefix = '<span class="source-label">' + escapeHtml(group.sources.join('/')) + ':</span> ';
                }
            }
            const linkHtml = group.sources.some(s => s) && asLink && linkValue
                ? '<a href="' + escapeHtml(linkValue) + '" target="_blank" rel="noopener noreferrer">' + safeVal + '</a>'
                : safeVal;
            // Manual entries carry a date: show it as a tooltip on hover
            const valueHtml = group.date
                ? '<span title="Recorded on ' + escapeHtml(group.date) + '">' + linkHtml + '</span>'
                : linkHtml;
            html += sourcePrefix + valueHtml;
            if (g < entriesByGroup.length - 1) {
                html += '<br>';
            }
        }

        return html;
    }

    function syncValueModeButtons(hasCommunityData) {
        // No longer needed — replaced by source toggle buttons
    }

    function buildZeroRecordsMessage() {
        const contributeLink = '<a href="https://github.com/WhereToPublish/WhereToPublish.github.io/wiki/4.-Contributing" target="_blank" rel="noopener noreferrer">contribute to the database</a>';
        const label = currentDatasetLabel || 'current dataset';
        return 'No matching journals found.<br> Try adjusting your filters or <br>' + contributeLink + '.';
    }

    // Helper: whether a row passes current APC filter
    function rowPassesApcAndField(row) {
        if (!row) return false;
        if (currentMinAPC === '0' && currentMaxAPC === '5000') return true;
        // N/A rows: include only when min slider is at 0
        if (row.__apcBin === -2) {
            return currentMinAPC === '0';
        }
        if (currentMinAPC !== '0' || currentMaxAPC !== '5000') {
            const apcRaw = row[5] ? String(row[5]) : '';
            const apcValue = apcRaw.replace(/[^\d]/g, '');
            if (apcValue === '') return false;
            const apc = parseInt(apcValue, 10);
            const minApc = parseInt(currentMinAPC, 10);
            const maxApc = parseInt(currentMaxAPC, 10);
            if (maxApc === 5000) {
                if (apc < minApc) return false;
            } else {
                if (apc < minApc || apc > maxApc) return false;
            }
        }
        return true;
    }

    function rowPassesFieldSourceFilter(row) {
        if (!row || !activeFieldSources || activeFieldSources.size === 0) return false;

        return getVisibleSourceData(row, 1, perColumnSourceFilters).some(entry => entry.value !== '');
    }

    function matchesPublisherFilter(row, filterKey) {
        const publisherType = row && row[3] ? String(row[3]) : '';
        switch (filterKey) {
            case 'For-profit':
                return publisherType.indexOf('For-profit') === 0;
            case 'Non-profit':
                return publisherType.indexOf('Non-profit') === 0;
            case 'University Press':
                return publisherType.indexOf('University Press') === 0;
            case 'Predatory For-profit':
                return publisherType.indexOf('Predatory For-profit') === 0;
            case 'Unknown':
                return publisherType.trim() === '';
            default:
                return true;
        }
    }

    function matchesBusinessModelFilter(row, filterKey) {
        const businessModel = row && row[4] ? String(row[4]) : '';
        switch (filterKey) {
            case 'Diamond OA':
                return businessModel === 'Diamond OA';
            case 'Gold OA':
                return businessModel === 'Gold OA';
            case 'Hybrid':
                return businessModel === 'Hybrid';
            case 'Subscription':
                return businessModel === 'Subscription';
            case 'S2O':
                return businessModel === 'S2O';
            case 'Unknown':
                return businessModel.trim() === '';
            default:
                return true;
        }
    }

    // Source toggle buttons — dynamically generated from data sources
    function createSourceToggleButtons(allSources, currentSources, dt) {
        const container = $('#valueModeToggle');
        container.empty();
        currentSources = currentSources || new Set(allSources);

        for (const source of allSources) {
            const isActive = currentSources.has(source);
            const isPartial = partiallyActiveSources.has(source);
            const $btn = $('<button>')
                .addClass('data-source-button')
                .addClass('source-toggle-button')
                .attr('data-source', source)
                .text(formatSourceName(source))
                .toggleClass('active', isActive)
                .toggleClass('partial-active', !isActive && isPartial)
                .on('click', function () {
                    const $this = $(this);
                    const src = $this.attr('data-source');
                    if (currentSources.has(src)) {
                        // Don't allow unchecking the last source
                        if (currentSources.size > 1) {
                            currentSources.delete(src);
                            $this.removeClass('active');
                            // Update partial state: remove if no column overrides remain
                            updatePartialState(allSources, currentSources);
                        }
                    } else {
                        currentSources.add(src);
                        $this.addClass('active');
                        $this.removeClass('partial-active');
                        partiallyActiveSources.delete(src);
                    }
                    // Refresh table data so rows are correctly added/removed based on activeSources
                    refreshTableData();
                    // Sync header dropdown checkboxes with the new activeSources
                    syncColumnSourceFilterCheckboxes();
                });
            container.append($btn);
        }
    }

    // Track which sources have per-column overrides while globally disabled
    function updatePartialState(allSources, currentSources) {
        partiallyActiveSources.clear();
        for (const colKey of Object.keys(perColumnSourceFilters)) {
            const sources = perColumnSourceFilters[colKey];
            if (sources instanceof Set) {
                for (const src of sources) {
                    if (!currentSources.has(src)) {
                        partiallyActiveSources.add(src);
                    }
                }
            }
        }
    }

    // Profit status filter buttons
    $('#allPublishers').on('click', function () {
        $('.profit-status-button').removeClass('active');
        $(this).addClass('active');
        if (dataTable) {
            currentPublisherTypeFilter = 'all';
            dataTable.column(3).search('').page(0).draw('page');
        }
    });
    $('#forProfitPublishers').on('click', function () {
        $('.profit-status-button').removeClass('active');
        $(this).addClass('active');
        if (dataTable) {
            currentPublisherTypeFilter = 'For-profit';
            dataTable.column(3).search(currentPublisherTypeFilter, false, false, false).page(0).draw('page');
        }
    });
    $('#universityPressPublishers').on('click', function () {
        $('.profit-status-button').removeClass('active');
        $(this).addClass('active');
        if (dataTable) {
            currentPublisherTypeFilter = 'University Press';
            dataTable.column(3).search(currentPublisherTypeFilter, false, false, false).page(0).draw('page');
        }
    });
    $('#nonProfitPublishers').on('click', function () {
        $('.profit-status-button').removeClass('active');
        $(this).addClass('active');
        if (dataTable) {
            currentPublisherTypeFilter = 'Non-profit';
            dataTable.column(3).search(currentPublisherTypeFilter, false, false, false).page(0).draw('page');
        }
    });
    $('#predatoryForProfitPublishers').on('click', function () {
        $('.profit-status-button').removeClass('active');
        $(this).addClass('active');
        if (dataTable) {
            currentPublisherTypeFilter = 'Predatory For-profit';
            dataTable.column(3).search(currentPublisherTypeFilter, false, false, false).page(0).draw('page');
        }
    });
    $('#unknownPublishers').on('click', function () {
        $('.profit-status-button').removeClass('active');
        $(this).addClass('active');
        if (dataTable) {
            currentPublisherTypeFilter = 'Unknown';
            // Match rows whose resolved publisher_type is empty
            dataTable.column(3).search('^(\\s*)$', true, false, false).page(0).draw('page');
        }
    });

    // Business model filter buttons
    // Maps a business model filter key to the DataTables column search pattern
    function businessModelSearchPattern(filterKey) {
        switch (filterKey) {
            case 'Gold OA':
                return '^Gold OA$';
            case 'Diamond OA':
                return '^Diamond OA$';
            case 'Hybrid':
                return '^Hybrid$';
            case 'Subscription':
                return '^Subscription$';
            case 'S2O':
                return '^S2O$';
            case 'Unknown':
                // Match rows whose resolved business_model is empty
                return '^(\\s*)$';
            default:
                return '';
        }
    }
    function applyBusinessModelFilter(filterKey) {
        currentBusinessModelFilter = filterKey;
        if (dataTable) {
            dataTable.column(4).search(businessModelSearchPattern(filterKey), true, false, true).page(0).draw('page');
        }
    }
    $('#allBusinessModels').on('click', function () {
        $('.business-model-button').removeClass('active');
        $(this).addClass('active');
        applyBusinessModelFilter('all');
    });
    $('#goldOABusinessModel').on('click', function () {
        $('.business-model-button').removeClass('active');
        $(this).addClass('active');
        applyBusinessModelFilter('Gold OA');
    });
    $('#diamondOABusinessModel').on('click', function () {
        $('.business-model-button').removeClass('active');
        $(this).addClass('active');
        applyBusinessModelFilter('Diamond OA');
    });
    $('#hybridBusinessModel').on('click', function () {
        $('.business-model-button').removeClass('active');
        $(this).addClass('active');
        applyBusinessModelFilter('Hybrid');
    });
    $('#subscriptionBusinessModel').on('click', function () {
        $('.business-model-button').removeClass('active');
        $(this).addClass('active');
        applyBusinessModelFilter('Subscription');
    });
    $('#s2oBusinessModel').on('click', function () {
        $('.business-model-button').removeClass('active');
        $(this).addClass('active');
        applyBusinessModelFilter('S2O');
    });
    $('#unknownBusinessModel').on('click', function () {
        $('.business-model-button').removeClass('active');
        $(this).addClass('active');
        applyBusinessModelFilter('Unknown');
    });

    // APC distribution - optimized to use pre-computed bins
    function calculateAPCDistribution(data) {
        let naCount = 0;
        data.forEach(row => {
            if (row.__apcBin === -2) {
                naCount++;
            }
        });
        const distribution = [naCount, ...Array(cachedApcBins.length - 1).fill(0)];
        data.forEach(row => {
            if (row.__apcBin !== undefined && row.__apcBin >= 0) {
                distribution[row.__apcBin + 1]++;
            }
        });
        return {bins: ['N/A', ...cachedApcBins.slice(0, -1)], distribution};
    }

    // Histogram render
    function renderHistogram(distribution, maxCount) {
        const histogramContainer = $('#apcHistogram');
        histogramContainer.empty();
        const bins = distribution && Array.isArray(distribution.bins) ? distribution.bins : [];
        const counts = distribution && Array.isArray(distribution.distribution) ? distribution.distribution : [];
        if (!bins.length || !counts.length || histogramContainer.length === 0) {
            lastHistogramSnapshot = null;
            return;
        }
        const resolvedMax = maxCount || Math.max(...counts, 1);
        lastHistogramSnapshot = {distribution: {bins: [...bins], distribution: [...counts]}, maxCount: resolvedMax};
        for (let i = 0; i < counts.length; i++) {
            const heightPercent = (counts[i] / resolvedMax) * 100;
            const bar = $('<div>')
                .addClass('apc-histogram-bar')
                .css('height', heightPercent + '%');
            if (i === 0) {
                bar.addClass('apc-histogram-bar-na');
                bar.attr('title', counts[i] + ' journals with unknown APC');
            } else {
                const upperBound = bins[i + 1] !== undefined ? bins[i + 1] : bins[i];
                bar.attr('title', counts[i] + ' journals with APC between ' + bins[i] + '\u20ac and ' + upperBound + '\u20ac');
            }
            if (counts[i] > 0) {
                bar.append(
                    $('<div>')
                        .addClass('apc-histogram-label')
                        .text(counts[i])
                );
            }
            histogramContainer.append(bar);
        }
    }

    // Recompute only histogram based on current filtered rows
    function refreshHistogramFromTable(tableApi) {
        const filteredData = tableApi.rows({search: 'applied'}).data().toArray();
        const distribution = calculateAPCDistribution(filteredData);
        renderHistogram(distribution);
    }

    // Recompute and update counts for publisher type and business model buttons
    function refreshCountsFromTable(tableApi) {
        tableApi.column(3).search('');
        tableApi.column(4).search('');
        const allRows = tableApi.rows({search: 'applied'}).data().toArray();

        if (currentPublisherTypeFilter === 'Unknown') {
            tableApi.column(3).search('^(\\s*)$', true, false, false);
        } else if (currentPublisherTypeFilter !== 'all') {
            tableApi.column(3).search(currentPublisherTypeFilter, false, false, false);
        }
        if (currentBusinessModelFilter !== 'all') {
            tableApi.column(4).search(businessModelSearchPattern(currentBusinessModelFilter), true, false, true);
        }

        let publisherConsidered = 0;
        let businessConsidered = 0;

        const publisherTypeCounts = {'For-profit': 0, 'Non-profit': 0, 'University Press': 0, 'Predatory For-profit': 0, 'Unknown': 0};
        const businessModelCounts = {'Gold OA': 0, 'Diamond OA': 0, 'Hybrid': 0, 'Subscription': 0, 'S2O': 0, 'Unknown': 0};

        allRows.forEach((row) => {
            if (!rowPassesApcAndField(row)) return;

            const publisherType = row && row[3] ? String(row[3]) : '';
            const businessModel = row && row[4] ? String(row[4]) : '';

            const matchesBM = matchesBusinessModelFilter(row, currentBusinessModelFilter);
            const matchesPub = matchesPublisherFilter(row, currentPublisherTypeFilter);

            if (matchesBM) {
                publisherConsidered++;
                if (publisherType === 'Non-profit') publisherTypeCounts['Non-profit']++;
                else if (publisherType.indexOf('For-profit') === 0) publisherTypeCounts['For-profit']++;
                else if (publisherType.indexOf('University Press') === 0) publisherTypeCounts['University Press']++;
                else if (publisherType.indexOf('Predatory For-profit') === 0) publisherTypeCounts['Predatory For-profit']++;
                else if (publisherType.trim() === '') publisherTypeCounts['Unknown']++;
            }

            if (matchesPub) {
                businessConsidered++;
                if (businessModel === 'Gold OA') businessModelCounts['Gold OA']++;
                else if (businessModel === 'Diamond OA') businessModelCounts['Diamond OA']++;
                else if (businessModel === 'Hybrid') businessModelCounts['Hybrid']++;
                else if (businessModel === 'Subscription') businessModelCounts['Subscription']++;
                else if (businessModel === 'S2O') businessModelCounts['S2O']++;
                else if (businessModel.trim() === '') businessModelCounts['Unknown']++;
            }
        });

        $('#allPublishers').text('All Publishers (' + publisherConsidered + ')');
        $('#forProfitPublishers').text('For-profit (' + (publisherTypeCounts['For-profit'] || 0) + ')');
        $('#nonProfitPublishers').text('Non-profit (' + (publisherTypeCounts['Non-profit'] || 0) + ')');
        $('#universityPressPublishers').text('University Press (' + (publisherTypeCounts['University Press'] || 0) + ')');
        $('#predatoryForProfitPublishers').text('Predatory For-profit (' + (publisherTypeCounts['Predatory For-profit'] || 0) + ')');
        $('#unknownPublishers').text('Unknown (' + (publisherTypeCounts['Unknown'] || 0) + ')');

        $('#allBusinessModels').text('All Business Models (' + businessConsidered + ')');

        const modelButtons = [
            {id: '#goldOABusinessModel', label: 'Gold OA', key: 'Gold OA'},
            {id: '#diamondOABusinessModel', label: 'Diamond OA', key: 'Diamond OA'},
            {id: '#hybridBusinessModel', label: 'Hybrid', key: 'Hybrid'},
            {id: '#subscriptionBusinessModel', label: 'Subscription', key: 'Subscription'},
            {id: '#s2oBusinessModel', label: 'S2O', key: 'S2O'},
            {id: '#unknownBusinessModel', label: 'Unknown', key: 'Unknown'}
        ];

        modelButtons.forEach(function (btn) {
            const count = businessModelCounts[btn.key] || 0;
            const $button = $(btn.id);
            $button.text(btn.label + ' (' + count + ')');

            if (count === 0) {
                $button.addClass('hidden');
                if ($button.hasClass('active')) {
                    $button.removeClass('active');
                    $('.business-model-button').removeClass('active');
                    $('#allBusinessModels').addClass('active');
                    currentBusinessModelFilter = 'all';
                    tableApi.column(4).search('').page(0).draw('page');
                }
            } else {
                $button.removeClass('hidden');
            }
        });
    }

    // Function to update APC label display
    function updateApcLabel() {
        if (currentMinAPC === '0' && currentMaxAPC === '5000') {
            $('#apcValue').text('All APCs');
        } else if (currentMinAPC === '0') {
            $('#apcValue').text('\u2264 ' + currentMaxAPC + ' \u20ac (N/A included)');
        } else if (currentMaxAPC === '5000') {
            $('#apcValue').text('\u2265 ' + currentMinAPC + ' \u20ac (N/A excluded)');
        } else {
            $('#apcValue').text(currentMinAPC + ' \u20ac - ' + currentMaxAPC + ' \u20ac (N/A excluded)');
        }
    }

    // Function to update range slider background
    function updateRangeSliderBackground() {
        const min = parseInt(currentMinAPC);
        const max = parseInt(currentMaxAPC);
        const rangeMin = 0;
        const rangeMax = 5000;

        const percentMin = ((min - rangeMin) / (rangeMax - rangeMin)) * 100;
        const percentMax = ((max - rangeMin) / (rangeMax - rangeMin)) * 100;

        const minSlider = $('#apcSliderMin')[0];
        if (minSlider) {
            minSlider.style.setProperty('--min-percent', percentMin + '%');
            minSlider.style.setProperty('--max-percent', percentMax + '%');
        }
    }

    // APC min slider filter with debouncing
    $('#apcSliderMin').off('input').on('input', function () {
        let minVal = parseInt($(this).val());
        let maxVal = parseInt($('#apcSliderMax').val());

        if (minVal > maxVal) {
            minVal = maxVal;
            $(this).val(minVal);
        }

        currentMinAPC = String(minVal);
        updateApcLabel();
        updateRangeSliderBackground();

        if (searchDebounceTimer) {
            clearTimeout(searchDebounceTimer);
        }

        searchDebounceTimer = setTimeout(function () {
            if (dataTable) {
                dataTable.page(0).draw();
            }
        }, 20);
    });

    // APC max slider filter with debouncing
    $('#apcSliderMax').off('input').on('input', function () {
        let maxVal = parseInt($(this).val());
        let minVal = parseInt($('#apcSliderMin').val());

        if (maxVal < minVal) {
            maxVal = minVal;
            $(this).val(maxVal);
        }

        currentMaxAPC = String(maxVal);
        updateApcLabel();
        updateRangeSliderBackground();

        if (searchDebounceTimer) {
            clearTimeout(searchDebounceTimer);
        }

        searchDebounceTimer = setTimeout(function () {
            if (dataTable) {
                dataTable.page(0).draw();
            }
        }, 20);
    });

    // Fetch and parse db.json (try .gz first, fall back to uncompressed)
    async function fetchDbJson(dataSource, activeSources, perColumnFilters) {
        try {
            // Try the gzip-compressed version first (much faster over the network)
            const gzUrl = dataSource.replace('.json', '.json.gz');
            let json;
            try {
                const gzResponse = await fetch(gzUrl, {cache: 'no-store'});
                if (gzResponse.ok) {
                    // Browser auto-decompresses when Content-Encoding: gzip is set
                    json = await gzResponse.json();
                    console.log('Loaded compressed ' + gzUrl);
                } else {
                    throw new Error('Not found');
                }
            } catch (e) {
                // Fall back to uncompressed JSON
                const response = await fetch(dataSource, {cache: 'no-store'});
                if (!response.ok) {
                    console.error('Failed to fetch ' + dataSource + ': ' + response.statusText);
                    return {data: []};
                }
                json = await response.json();
                console.log('Loaded uncompressed ' + dataSource);
            }
            const journals = json.journals || [];
            cachedJournals = journals;
            const frontendConfig = json._frontend_config || null;
            if (frontendConfig) {
                buildColumnConfig(frontendConfig);
            }
            return parseDbJson(journals, activeSources, perColumnFilters);
        } catch (error) {
            console.error('Error fetching db.json:', error);
            return {data: []};
        }
    }

    // Clear state from previous CSV-based format (no longer valid for db.json)
    try { localStorage.removeItem('wtp_global_state_v1'); } catch(e) { /* ignore */ }
    try {
        for (const key of ['DataTable-journalTable_generalist', 'DataTable-journalTable_all_biology',
            'all_sources_generalist', 'all_sources_all_biology', 'all_sources_anatomy_physiology',
            'all_sources_cancer', 'all_sources_development', 'all_sources_ecology_evolution',
            'all_sources_genetics_genomics', 'all_sources_immunology', 'all_sources_molecular_cellular_biology',
            'all_sources_neurosciences', 'all_sources_plants']) {
            localStorage.removeItem(key);
        }
    } catch(e) { /* ignore */ }

    let loadTableInProgress = false;
    async function loadTable(dataSource = DATA_SOURCE) {
        if (loadTableInProgress) return;
        loadTableInProgress = true;
        console.time('loadTable');
        try {
            let currentSearch = '';
            if (dataTable) {
                currentSearch = dataTable.search();

                if ($('.dtcc-dropdown').length > 0) {
                    $(document).trigger('click');
                    await new Promise(resolve => {
                        const checkRemoved = setInterval(() => {
                            if ($('.dtcc-dropdown').length === 0) {
                                clearInterval(checkRemoved);
                                resolve();
                            }
                        }, 5);
                        setTimeout(() => {
                            clearInterval(checkRemoved);
                            resolve();
                        }, 200);
                    });
                }

                dataTable.off('column-visibility.dt');

                if (fixedHeaderResizeHandler) {
                    $(window).off('resize', fixedHeaderResizeHandler);
                    fixedHeaderResizeHandler = null;
                }

                try {
                    var fhInstance = dataTable.settings()[0]._fixedHeader;
                    if (fhInstance && typeof fhInstance.destroy === 'function') {
                        fhInstance.destroy();
                    }
                } catch (e) { /* FixedHeader cleanup failed - continue */ }

                try {
                    $(window).off('resize.dtr orientationchange.dtr');
                    dataTable.off('.dtr');
                    $(dataTable.table().body()).off('.dtr');
                    $(dataTable.table().node()).removeClass('dtr-inline collapsed');
                } catch (e) { /* Responsive cleanup failed - continue */ }

                dataTable.destroy(false);
                $('#journalTable tbody').empty();
            }

            // Register source visibility search filter
            if (!apcSearchRegistered) {
                $.fn.dataTableExt.search.push(function (settings, data, dataIndex) {
                    if (!settings.nTable || settings.nTable.id !== 'journalTable') return true;
                    const row = settings.aoData[dataIndex] ? settings.aoData[dataIndex]._aData : null;
                    if (!row || !row.__sourceData) return true;
                    const journalSourceData = (row.__sourceData || [])[0] || [];
                    const journalColumnFilter = perColumnSourceFilters && perColumnSourceFilters[0];
                    return journalSourceData.some(function (entry) {
                        if (journalColumnFilter) {
                            if (journalColumnFilter.size === 0) return false;
                            return journalColumnFilter.has(entry.source) && activeSources.has(entry.source);
                        }
                        return activeSources.has(entry.source);
                    });
                });
                // Register APC search filter
                $.fn.dataTableExt.search.push(function (settings, data, dataIndex) {
                    if (!settings.nTable || settings.nTable.id !== 'journalTable') return true;
                    const row = settings.aoData[dataIndex] ? settings.aoData[dataIndex]._aData : null;
                    if (currentMinAPC === '0' && currentMaxAPC === '5000') return true;
                    if (row && row.__apcBin === -2) {
                        return currentMinAPC === '0';
                    }
                    const apcRaw = data && data[5] ? data[5] : '';
                    const apcValue = apcRaw.replace(/[^\d]/g, '');
                    if (apcValue === '') return false;
                    const apc = parseInt(apcValue, 10);
                    const minApc = parseInt(currentMinAPC, 10);
                    const maxApc = parseInt(currentMaxAPC, 10);
                    if (maxApc === 5000) {
                        return apc >= minApc;
                    }
                    return apc >= minApc && apc <= maxApc;
                });
                apcSearchRegistered = true;
            }

            // Show loading indicator
            $('#journalTable').parent().append('<p id="loading-indicator">Loading data...</p>');
            $('#journalTable').hide();

            console.time('fetchDbJson');
            const parsed = await fetchDbJson(dataSource, activeSources, perColumnSourceFilters);
            console.timeEnd('fetchDbJson');
            const {
                data: tableData,
                allHeadersText,
                defaultVisibleHeaders,
                mandatoryHeaders,
                apcBins,
                fieldSources,
                allSources: allDataSources,
                hasCommunityData
            } = parsed;

            // Create source toggle buttons
            const sourcesToToggle = allDataSources || fieldSources;
            allSourcesForToggles = sourcesToToggle;
            if (activeSources.size === 0) {
                activeSources = new Set(sourcesToToggle);
            }
            console.time('updatePartialState');
            updatePartialState(sourcesToToggle, activeSources);
            console.timeEnd('updatePartialState');
            console.time('createSourceToggleButtons');
            createSourceToggleButtons(sourcesToToggle, activeSources, dataTable);
            console.timeEnd('createSourceToggleButtons');

            if (apcBins) {
                cachedApcBins = apcBins;
            }

            if (tableData && tableData.length > 0) {
                // Render table headers (must be done before DataTable creation)
                console.time('renderHeaders');
                renderHeaders(allHeadersText);
                console.timeEnd('renderHeaders');
                const desiredVisible = allHeadersText.map(h => mandatoryHeaders.has(h) || defaultVisibleHeaders.has(h));
                const toHide = desiredVisible.map((v, i) => (v ? null : i)).filter(i => i !== null);
                let firstDrawCompleted = false;

                console.time('DataTable initialization');
                dataTable = $('#journalTable').DataTable({
                    data: tableData,
                    scrollX: false,
                    paging: true,
                    pageLength: 1000,
                    lengthMenu: [1000, 2500, 5000, 10000],
                    search: {
                        smart: true,
                        regex: false,
                        caseInsensitive: true,
                        search: currentSearch
                    },
                    columnControl: [
                        'order',
                        {
                            extend: 'dropdown',
                            text: '<i class="fa-solid fa-droplet"></i> Sources',
                            className: 'columnSourceFilter',
                            content: [{
                                extend: 'columnSourceFilter',
                                sources: allDataSources,
                                title: 'Filter by source'
                            }]
                        },
                        {
                            extend: 'dropdown',
                            icon: 'search',
                            className: 'searchList',
                            content: [
                                // Options auto-derive from the column's filter values.
                                // orthogonal: 'filter' makes the label use the clean
                                // resolved value (no source prefix) for every column,
                                // instead of the display HTML that includes "Source:".
                                // journalToRow also normalizes publisher_type to canonical
                                // labels (normalizePublisherType), so the vendor's
                                // case-sensitive exact-match filter works across sources.
                                {extend: 'searchList', orthogonal: 'filter', title: 'Filter by value'}
                            ]
                        }
                    ],
                    ordering: {
                        indicators: false,
                        handler: false
                    },
                    info: true,
                    dom: '<"top-row"Bflitp>rt<"bottom-row"lp><"clear">',
                    footerCallback: function (row, data, start, end, display) {
                        $(row).find('td').css('text-align', 'center');
                        $(row).find('td').html('');
                    },
                    stateSave: true,
                    stateDuration: -1,
                    stateSaveCallback: function (settings, data) {
                        try {
                            const stateToSave = {
                                time: data.time,
                                start: data.start,
                                length: data.length,
                                order: data.order,
                                search: data.search,
                                columns: data.columns,
                                custom: data.custom
                            };
                            localStorage.setItem('wtp_global_state_v1', JSON.stringify(stateToSave));
                        } catch (e) {
                            console.warn('Failed to save state:', e);
                        }
                    },
                    stateLoadCallback: function (settings) {
                        try {
                            const raw = localStorage.getItem('wtp_global_state_v1');
                            return raw ? JSON.parse(raw) : null;
                        } catch (e) {
                            return null;
                        }
                    },
                    fixedHeader: window.innerWidth > FIXEDHEADER_BREAKPOINT,
                    buttons: [
                        {
                            extend: 'csvHtml5',
                            text: '<i class="fas fa-download"></i> Download CSV',
                            title: 'WhereToPublish',
                            exportOptions: {
                                columns: ':visible'
                            }
                        },
                        {
                            extend: 'colvis',
                            text: '<i class="fas fa-columns"></i> Show/Hide more columns',
                            columns: ':not(.noVis)',
                            postfixButtons: [
                                {
                                    text: 'Reset columns',
                                    className: 'dt-button--reset',
                                    action: function (e, dt/*, node, config*/) {
                                        try {
                                            allHeadersText.forEach(function (header, idx) {
                                                var mustShow = mandatoryHeaders.has(header) || defaultVisibleHeaders.has(header);
                                                dt.column(idx).visible(mustShow, false);
                                            });
                                            dt.columns.adjust().draw(false);
                                            if (dt.state && typeof dt.state.save === 'function') {
                                                dt.state.save();
                                            }
                                        } catch (err) {
                                            // no-op
                                        }
                                    }
                                }
                            ]
                        },
                        {
                            text: '<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" style="vertical-align: -2px;"><line x1="4" x2="20" y1="12" y2="12"></line><line x1="4" x2="20" y1="6" y2="6"></line><line x1="4" x2="20" y1="18" y2="18"></line></svg> <i class="fas fa-rotate-left"></i> Reset source filters',
                            title: 'Re-enable every source in the global toggle and in each column source filter',
                            action: function (e, dt) {
                                // Clear per-column source overrides
                                perColumnSourceFilters = {};
                                activeFieldSources = new Set();
                                // Re-enable all sources globally
                                activeSources = new Set(allDataSources);
                                updatePartialState(allDataSources, activeSources);
                                createSourceToggleButtons(allDataSources, activeSources, dt);
                                syncColumnSourceFilterCheckboxes();
                                refreshTableData();
                                if (dt.state && typeof dt.state.save === 'function') {
                                    dt.state.save();
                                }
                            }
                        },
                        {
                            text: '<i class="fas fa-magnifying-glass"></i> <i class="fas fa-rotate-left"></i> Reset value filters',
                            title: 'Clear the global search, every column value filter, the APC range and the publisher/business-model buttons',
                            action: function (e, dt) {
                                dt.search('').draw();
                                dt.columns().every(function () {
                                    this.search('');
                                    this.columnControl.searchClear();
                                });
                                // Reset APC range slider
                                currentMinAPC = '0';
                                currentMaxAPC = '5000';
                                $('#apcSliderMin').val(0);
                                $('#apcSliderMax').val(5000);
                                updateApcLabel();
                                updateRangeSliderBackground();
                                // Reset publisher type + business model buttons
                                currentPublisherTypeFilter = 'all';
                                currentBusinessModelFilter = 'all';
                                $('.profit-status-button').removeClass('active');
                                $('#allPublishers').addClass('active');
                                $('.business-model-button').removeClass('active');
                                $('#allBusinessModels').addClass('active');
                                dt.draw();
                                if (dt.state && typeof dt.state.save === 'function') {
                                    dt.state.save();
                                }
                            }
                        }
                    ],
                    stateSaveParams: function (settings, data) {
                        data.custom = data.custom || {};
                        data.custom.apcMin = currentMinAPC;
                        data.custom.apcMax = currentMaxAPC;
                    },
                    stateLoadParams: function (settings, data) {
                        if (data && data.custom) {
                            if (data.custom.apcMin !== undefined) {
                                currentMinAPC = String(data.custom.apcMin);
                                $('#apcSliderMin').val(currentMinAPC);
                            } else {
                                currentMinAPC = '0';
                                $('#apcSliderMin').val(0);
                            }

                            if (data.custom.apcMax !== undefined) {
                                currentMaxAPC = String(data.custom.apcMax);
                                $('#apcSliderMax').val(currentMaxAPC);
                            } else {
                                currentMaxAPC = '5000';
                                $('#apcSliderMax').val(5000);
                            }

                            updateApcLabel();
                            updateRangeSliderBackground();
                        } else {
                            currentMinAPC = '0';
                            currentMaxAPC = '5000';
                            $('#apcSliderMin').val(0);
                            $('#apcSliderMax').val(5000);
                            updateApcLabel();
                            updateRangeSliderBackground();
                        }
                    },
                    autoWidth: true,
                    responsive: true,
                    columnDefs: [
                        // Force plain string type: the journal column contains
                        // HTML spans, which makes DataTables auto-detect the
                        // 'html-utf8' type and sort via localeCompare on the
                        // display render (~7s for 46k rows). Plain string
                        // sorting on the raw data is much faster.
                        {targets: '_all', type: 'string'},
                        {targets: [0, 3, 4, 5], className: 'noVis'},
                        {targets: 0, responsivePriority: 1},
                        {targets: 1, responsivePriority: 2},
                        {targets: 5, responsivePriority: 1000000},
                        {targets: [3, 4], responsivePriority: 10000000},
                        {
                            targets: '_all',
                            render: function (data, type, row, meta) {
                                // Only build display HTML for the 'display' type.
                                // Returning raw data for sort/type/filter keeps
                                // DataTables' type detection and sorting fast
                                // (sorting HTML strings via localeCompare was
                                // taking ~7s for 46k rows).
                                if (type !== 'display') return data;
                                return buildCellDisplay(data, type, row, meta, false, '', perColumnSourceFilters);
                            }
                        },
                        {},
                        {
                            targets: 9,
                            render: function (data, type, row, meta) {
                                if (type !== 'display') return data;
                                if (row && row[9]) {
                                    return buildCellDisplay(row[9], type, row, meta, true, row[9], perColumnSourceFilters);
                                }
                                return buildCellDisplay(data, type, row, meta, false, '', perColumnSourceFilters);
                            }
                        },
                        ...(toHide.length ? [{targets: toHide, visible: false}] : [])
                    ],
                    language: {
                        info: "Showing _START_ to _END_ of _TOTAL_ journals",
                        infoEmpty: "No journals available",
                        emptyTable: "No journal data available",
                        search: "",
                        zeroRecords: buildZeroRecordsMessage(),
                        lengthMenu: "_MENU_ Journals per page"
                    },
                    rowCallback: function (row, data) {
                        const $row = $(row);
                        const publisherType = data[3];
                        if (!publisherType) return;

                        $row[0].className = $row[0].className.replace(/\b(for-profit-row|for-profit-society-run-row|university-press-row|university-press-society-run-row|non-profit-row)\b/g, '').trim();

                        if (publisherType === 'For-profit') {
                            $row.addClass('for-profit-row');
                        } else if (publisherType.startsWith('For-profit')) {
                            $row.addClass('for-profit-society-run-row');
                        } else if (publisherType === 'University Press') {
                            $row.addClass('university-press-row');
                        } else if (publisherType.startsWith('University Press')) {
                            $row.addClass('university-press-society-run-row');
                        } else if (publisherType === 'Non-profit') {
                            $row.addClass('non-profit-row');
                        }
                    },
                    preDrawCallback: function () {
                        if (!firstDrawCompleted) {
                            console.time('preDraw invalidate');
                            var table = this.api();
                            table.columns().every(function (index) {
                                this.settings()[0].aoColumns[index].bSearchable = this.visible();
                            });
                            table.rows().invalidate();
                            firstDrawCompleted = true;
                            console.timeEnd('preDraw invalidate');
                        }
                    },
                    drawCallback: function () {
                        var table = this.api();
                        console.time('drawCallback');
                        refreshHistogramFromTable(table);
                        refreshCountsFromTable(table);
                        // Highlight the search icon of columns that have an
                        // active searchList filter (fixed 'dtcc-list' search).
                        table.columns().every(function (index) {
                            var th = this.header();
                            var searchBtn = th.querySelector('button.dtcc-button_searchList');
                            if (searchBtn) {
                                searchBtn.classList.toggle('dtcc-filter-active', !!this.search.fixed('dtcc-list'));
                            }
                            // Highlight the Sources (droplet) icon when the
                            // column's source filter excludes at least one source.
                            var sourceBtn = th.querySelector('button.dtcc-button_columnSourceFilter');
                            if (sourceBtn) {
                                var colSources = perColumnSourceFilters[index];
                                var hasSourceFilter = !!(colSources && colSources.size < allDataSources.length);
                                sourceBtn.classList.toggle('dtcc-filter-active', hasSourceFilter);
                            }
                        });
                        console.timeEnd('drawCallback');
                    },
                    initComplete: function () {
                        console.timeEnd('DataTable initialization');
                        console.time('initComplete callback');
                        var table = this.api();

                        $('.dt-input').attr('placeholder', 'Search terms...');

                        // Sync publisher and business model filter buttons with restored state
                        $('.profit-status-button').removeClass('active');
                        const pubSearch = table.column(3).search();
                        if (!pubSearch) {
                            $('#allPublishers').addClass('active');
                            currentPublisherTypeFilter = 'all';
                        } else if (pubSearch.indexOf('For-profit') === 0) {
                            $('#forProfitPublishers').addClass('active');
                            currentPublisherTypeFilter = 'For-profit';
                        } else if (pubSearch.indexOf('Non-profit') === 0) {
                            $('#nonProfitPublishers').addClass('active');
                            currentPublisherTypeFilter = 'Non-profit';
                        } else if (pubSearch.indexOf('University Press') === 0) {
                            $('#universityPressPublishers').addClass('active');
                            currentPublisherTypeFilter = 'University Press';
                        } else if (pubSearch.indexOf('Predatory For-profit') === 0) {
                            $('#predatoryForProfitPublishers').addClass('active');
                            currentPublisherTypeFilter = 'Predatory For-profit';
                        } else if (pubSearch.indexOf('^(') === 0) {
                            $('#unknownPublishers').addClass('active');
                            currentPublisherTypeFilter = 'Unknown';
                        } else {
                            $('#allPublishers').addClass('active');
                            currentPublisherTypeFilter = 'all';
                        }

                        $('.business-model-button').removeClass('active');
                        const bmSearch = table.column(4).search();
                        const bmPatternToFilter = {
                            '^Gold OA$': 'Gold OA',
                            '^Diamond OA$': 'Diamond OA',
                            '^Hybrid$': 'Hybrid',
                            '^Subscription$': 'Subscription',
                            '^S2O$': 'S2O',
                            '^(\\s*)$': 'Unknown'
                        };
                        const bmFilterKey = bmPatternToFilter[bmSearch];
                        if (bmFilterKey) {
                            const bmFilterToButton = {
                                'Gold OA': '#goldOABusinessModel',
                                'Diamond OA': '#diamondOABusinessModel',
                                'Hybrid': '#hybridBusinessModel',
                                'Subscription': '#subscriptionBusinessModel',
                                'S2O': '#s2oBusinessModel',
                                'Unknown': '#unknownBusinessModel'
                            };
                            $(bmFilterToButton[bmFilterKey]).addClass('active');
                            currentBusinessModelFilter = bmFilterKey;
                        } else {
                            $('#allBusinessModels').addClass('active');
                            currentBusinessModelFilter = 'all';
                        }

                        table.on('column-visibility.dt', function (e, settings, column, state) {
                            settings.aoColumns[column].bSearchable = state;
                            table.rows().invalidate().draw();
                        });

                        updateRangeSliderBackground();

                        var fixedHeaderDebounceTimer = null;
                        fixedHeaderResizeHandler = function () {
                            clearTimeout(fixedHeaderDebounceTimer);
                            fixedHeaderDebounceTimer = setTimeout(function () {
                                if (window.innerWidth <= FIXEDHEADER_BREAKPOINT) {
                                    table.fixedHeader.disable();
                                } else {
                                    table.fixedHeader.enable();
                                }
                            }, 150);
                        };
                        $(window).on('resize', fixedHeaderResizeHandler);

                        table.columns.adjust().responsive.recalc();
                        console.timeEnd('initComplete callback');
                        console.time('afterInitComplete insideInit');
                        console.time('postInit show');
                        $('#loading-indicator').remove();
                        $('#journalTable').show();
                        console.timeEnd('postInit show');
                    }
                });
                console.timeEnd('afterInitComplete insideInit');
            } else if (tableData) {
                $('#journalTable').parent().append('<p>No data found in JSON after parsing.</p>');
                $('#loading-indicator').remove();
                $('#journalTable').show();
            }
        } catch (error) {
            console.error('Error loading or processing data:', error);
            $('#journalTable').parent().append('<p style="color:red;">Could not load data. Please ensure data/db.json exists and check the browser console for errors. ' + error.message + '</p>');
            $('#loading-indicator').remove();
            $('#journalTable').show();
        } finally {
            loadTableInProgress = false;
            console.timeEnd('loadTable');
            console.log('%c=== Performance Summary ===', 'color: #4CAF50; font-weight: bold; font-size: 14px');
            console.log('Dataset:', currentDatasetLabel);
            console.log('Check timing marks above for detailed breakdown');
            console.log('%c===========================', 'color: #4CAF50; font-weight: bold');
        }
    }

    // Modal functionality
    const closeModalButton = $('.close-modal');

    function openModal(modal) {
        modal.addClass('show');
        $('body').css('overflow', 'hidden');
    }

    function closeModal() {
        $('.modal').removeClass('show');
        $('body').css('overflow', '');
    }

    $(document).on('click', '.modal-trigger', function (e) {
        e.stopPropagation();
        const modalId = $(this).attr('data-modal');
        if (modalId) {
            const modal = $('#' + modalId);
            if (modal.length) {
                openModal(modal);
            }
        }
    });

    closeModalButton.on('click', function () {
        closeModal();
    });
    $('.modal').on('click', function (event) {
        if ($(event.target).is('.modal')) closeModal();
    });
    $(document).on('keydown', function (event) {
        if (event.key === 'Escape' && $('.modal.show').length) closeModal();
    });

    $('#copyBox').on('click', function () {
        const textToCopy = $('#copyContent').text();
        navigator.clipboard.writeText(textToCopy)
            .then(() => {
                $('#copyTooltip').css('opacity', '1');
                setTimeout(() => {
                    $('#copyTooltip').css('opacity', '0');
                }, 2000);
            })
            .catch(err => {
                console.error('Failed to copy: ', err);
            });
    });

    // Load default table
    currentDataSource = DEFAULT_DATA_SOURCE;
    currentDatasetLabel = 'All journals';
    loadTable(DEFAULT_DATA_SOURCE);
});