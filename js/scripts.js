/**
 * SciTLAS - Journal Selection Tool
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

// Columns where the source selection also filters rows.
let sourceFilteredColumns = new Set();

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

const PUBLISHER_TYPE_FILTERS = [
    {value: 'Non-profit', buttonId: 'nonProfitPublishers', searchValue: 'Non-profit'},
    {value: 'University Press', buttonId: 'universityPressPublishers', searchValue: 'University Press'},
    {value: 'For-profit', buttonId: 'forProfitPublishers', searchValue: 'For-profit'},
    {value: 'Predatory For-profit', buttonId: 'predatoryForProfitPublishers', searchValue: 'Predatory For-profit'},
    {value: 'Unknown', buttonId: 'unknownPublishers', searchValue: 'Unknown'}
];

const PUBLISHER_TYPE_SEARCH_LIST_OPTIONS = PUBLISHER_TYPE_FILTERS.map(filter => ({
    label: filter.value,
    value: filter.searchValue
}));

const BUSINESS_MODEL_FILTERS = [
    {value: 'Gold OA', buttonId: 'goldOABusinessModel', searchValue: 'Gold OA'},
    {value: 'Diamond OA', buttonId: 'diamondOABusinessModel', searchValue: 'Diamond OA'},
    {value: 'Hybrid', buttonId: 'hybridBusinessModel', searchValue: 'Hybrid'},
    {value: 'Subscription', buttonId: 'subscriptionBusinessModel', searchValue: 'Subscription'},
    {value: 'S2O', buttonId: 's2oBusinessModel', searchValue: 'S2O'},
    {value: 'Unknown', buttonId: 'unknownBusinessModel', searchValue: 'Unknown'}
];

const BUSINESS_MODEL_SEARCH_LIST_OPTIONS = BUSINESS_MODEL_FILTERS.map(filter => ({
    label: filter.value,
    value: filter.searchValue
}));

const BUSINESS_MODEL_CANONICAL = Object.fromEntries(
    BUSINESS_MODEL_FILTERS
        .filter(filter => filter.value !== 'Unknown')
        .map(filter => [filter.value.toLowerCase(), filter.value])
);

function normalizePublisherType(value) {
    if (!value) return value;
    return PUBLISHER_TYPE_CANONICAL[String(value).toLowerCase()] || value;
}

function publisherTypeFilterValue(value) {
    const type = normalizePublisherType(value || '');
    if (!type.trim()) return 'Unknown';
    if (type.startsWith('Predatory For-profit')) return 'Predatory For-profit';
    if (type.startsWith('For-profit')) return 'For-profit';
    if (type.startsWith('Non-profit')) return 'Non-profit';
    if (type.startsWith('University Press')) return 'University Press';
    return type;
}

function businessModelFilterValue(value) {
    const model = String(value || '').trim();
    if (!model) return 'Unknown';
    return BUSINESS_MODEL_CANONICAL[model.toLowerCase()] || model;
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
                // FIELD column uses its own column selection, gated by the global sources.
                const entry = allEntries.find(e => !e.source ||
                    (activeFieldSources.has(e.source) && activeSources.has(e.source)));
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

    const hasExplicitFieldFilter = perColumnFilters && perColumnFilters[1] instanceof Set;
    if ((activeFieldSources.size === 0 && !hasExplicitFieldFilter) ||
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
            if (FIELD_MAP[index] === 'h_index') {
                const $infoIcon = $('<button>').addClass('modal-trigger info-badge').attr('data-modal', 'hIndexModal').attr('aria-label', 'About the journal H-index').attr('type', 'button').text('i');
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
    const themeToggle = document.getElementById('themeToggle');
    themeToggle.setAttribute('aria-pressed', String(document.documentElement.classList.contains('dark')));
    themeToggle.addEventListener('click', function () {
        const dark = document.documentElement.classList.toggle('dark');
        themeToggle.setAttribute('aria-pressed', String(dark));
        try {
            localStorage.setItem('wtp_theme', dark ? 'dark' : 'light');
        } catch (error) {
            console.warn('Could not save theme preference:', error);
        }
    });

    const DATA_SOURCE = 'data/db.json';
    const DEFAULT_DATA_SOURCE = DATA_SOURCE;
    let dataTable;
    let currentDataSource = null;
    let currentDatasetLabel = '';
    let currentMinAPC = '0';
    let currentMaxAPC = '5000';
    let apcSearchRegistered = false;
    let currentPublisherTypeFilters = new Set();
    let publisherTypeListFilterActive = false;
    let currentBusinessModelFilters = new Set();
    let businessModelListFilterActive = false;
    let currentValueMode = 'auto';
    let lastHistogramSnapshot = null;
    let cachedApcBins = generateApcBins(APC_HISTOGRAM_BINS);
    let searchDebounceTimer = null;
    let fixedHeaderResizeHandler = null;
    let allSourcesForToggles = [];
    let cachedJournals = null;

    function getColumnSourceSelection(colIndex) {
        const columnSources = perColumnSourceFilters[colIndex];
        if (columnSources instanceof Set) return columnSources;
        if (colIndex === 1) {
            return new Set(Array.from(activeFieldSources).filter(source => activeSources.has(source)));
        }
        return activeSources;
    }

    // Keep source filter dropdowns in sync with their column-specific selections.
    function syncColumnSourceFilterCheckboxes() {
        for (const colKey of Object.keys(columnSourceFilterCheckLists)) {
            var cl = columnSourceFilterCheckLists[colKey];
            if (!cl) continue;
            var btns = cl._s.buttons;
            var selectedSources = getColumnSourceSelection(Number(colKey));
            for (var i = 0; i < btns.length; i++) {
                btns[i].active(selectedSources.has(btns[i].value()));
            }
            cl._updateCount();
            const rowFilter = cl.element().querySelector('.source-row-filter input');
            if (rowFilter) rowFilter.checked = sourceFilteredColumns.has(Number(colKey));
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
                title: 'Display source'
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
                            updatePartialState(allSourcesForToggles, activeSources);
                            renderToggleButtonsInline();
                            if (redraw) {
                                dt.rows().invalidate('data').draw(false);
                            }
                        }
                    });
                checkList.add(config.sources.map(function (source) {
                    return {
                        label: formatSourceName(source),
                        value: source,
                        active: getColumnSourceSelection(colIndex).has(source)
                    };
                }));
                const rowFilterLabel = document.createElement('label');
                rowFilterLabel.className = 'source-row-filter';
                const rowFilterInput = document.createElement('input');
                rowFilterInput.type = 'checkbox';
                rowFilterInput.checked = sourceFilteredColumns.has(colIndex);
                rowFilterInput.addEventListener('change', function () {
                    if (this.checked) {
                        sourceFilteredColumns.add(colIndex);
                    } else {
                        sourceFilteredColumns.delete(colIndex);
                    }
                    dt.draw(false);
                });
                rowFilterLabel.append(rowFilterInput, document.createTextNode(' Keep only rows with selected sources'));
                checkList.element().append(rowFilterLabel);
                // Store reference so global toggle can sync checkboxes
                columnSourceFilterCheckLists[colIndex] = checkList;
                // Restore this column's source selection after DataTables restores its saved state.
                dt.on('stateLoaded', function () {
                    var selectedSources = getColumnSourceSelection(colIndex);
                    for (const source of config.sources) {
                        var btn = checkList.button(source);
                        if (btn) {
                            btn.active(selectedSources.has(source));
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

    // Re-render toggle buttons inline without full table reload
    function renderToggleButtonsInline() {
        const container = $('#valueModeToggle');
        for (const source of allSourcesForToggles) {
            const isActive = activeSources.has(source);
            const isPartial = partiallyActiveSources.has(source);
            let $btn = container.find('.data-source-button[data-source="' + source + '"]');
            if ($btn.length === 0) {
                $btn = $('<button>')
                    .addClass('data-source-button')
                    .addClass('source-toggle-button')
                    .attr('data-source', source)
                    .text(formatSourceName(source));
                $btn.on('click', function () {
                    toggleDataSource($(this).attr('data-source'));
                });
                container.append($btn);
            }
            $btn.toggleClass('active', isActive)
                .toggleClass('partial-active', isPartial);
        }
    }

    function toggleDataSource(source) {
        if (activeSources.has(source)) {
            if (activeSources.size <= 1) return;
            activeSources.delete(source);
            for (const columnSources of Object.values(perColumnSourceFilters)) {
                if (columnSources instanceof Set) {
                    columnSources.delete(source);
                }
            }
            activeFieldSources.delete(source);
        } else {
            activeSources.add(source);
            for (const columnSources of Object.values(perColumnSourceFilters)) {
                if (columnSources instanceof Set) {
                    columnSources.add(source);
                }
            }
            activeFieldSources.add(source);
        }

        updatePartialState(allSourcesForToggles, activeSources);
        renderToggleButtonsInline();
        refreshTableData();
        syncColumnSourceFilterCheckboxes();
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
            if (columnSources instanceof Set) {
                return sourceData.filter(function (entry) {
                    return !entry.source || (columnSources.has(entry.source) && activeSources.has(entry.source));
                });
            }
            return sourceData.filter(function (entry) {
                return !entry.source || (activeFieldSources.has(entry.source) && activeSources.has(entry.source));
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
        const url = document.querySelector('.contribute-link').href;
        const contributeLink = '<a href="' + escapeHtml(url) + '" class="modal-trigger" data-modal="contributeModal">contribute to the database</a>';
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

    function matchesPublisherFilter(row, filterValues) {
        if (filterValues.size === 0) return true;
        const publisherType = row && row[3] ? String(row[3]) : '';
        return filterValues.has(publisherTypeFilterValue(publisherType));
    }

    function matchesBusinessModelFilter(row, filterValues) {
        if (filterValues.size === 0) return true;
        const businessModel = businessModelFilterValue(row && row[4] ? String(row[4]) : '');
        return filterValues.has(businessModel);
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
                    toggleDataSource($(this).attr('data-source'));
                });
            container.append($btn);
        }
    }

    // Track sources whose column selections differ from the global selection.
    function updatePartialState(allSources, currentSources) {
        partiallyActiveSources.clear();
        for (const colKey of Object.keys(perColumnSourceFilters)) {
            const sources = perColumnSourceFilters[colKey];
            if (sources instanceof Set) {
                for (const src of allSources) {
                    if (sources.has(src) !== currentSources.has(src)) {
                        partiallyActiveSources.add(src);
                    }
                }
            }
        }
    }

    function publisherTypeSearchPattern(filterValues) {
        const selectedValues = PUBLISHER_TYPE_FILTERS
            .filter(filter => filterValues.has(filter.value))
            .map(filter => filter.searchValue);
        return selectedValues.length ? `^(${selectedValues.join('|')})$` : '';
    }

    function publisherTypeFiltersFromSearch(search) {
        if (!search) return new Set();
        if (search === '^(\\s*)$') return new Set(['Unknown']);

        const alternatives = search.match(/^\^\((.*)\)\$$/);
        const values = alternatives
            ? alternatives[1].split('|')
            : [search.replace(/^\^|\$$/g, '')];
        return new Set(values.filter(value =>
            PUBLISHER_TYPE_FILTERS.some(filter => filter.searchValue === value)
        ));
    }

    function updatePublisherTypeButtonHighlight(filterValues) {
        $('.profit-status-button').removeClass('active');
        if (filterValues.size === 0) {
            $('#allPublishers').addClass('active');
            return;
        }
        filterValues.forEach(filterValue => {
            const filter = PUBLISHER_TYPE_FILTERS.find(item => item.value === filterValue);
            if (filter) $('#' + filter.buttonId).addClass('active');
        });
    }

    function syncColumnSearchList(tableApi, columnIndex, filterValues) {
        const column = tableApi.column(columnIndex);
        const searchButton = column.header().querySelector('button.dtcc-button_searchList');
        if (!searchButton || searchButton.getAttribute('aria-expanded') !== 'true') return false;

        const list = tableApi.table().container().querySelector('.dtcc-dropdown .dtcc-list-buttons');
        if (!list) return false;

        list.querySelectorAll('button.dtcc-button').forEach(button => {
            const value = button.getAttribute('aria-label');
            const shouldBeActive = filterValues.has(value);
            const isActive = button.classList.contains('dtcc-button_active');
            if (isActive !== shouldBeActive) button.click();
        });
        return true;
    }

    function syncPublisherTypeSearchList(tableApi, filterValues = currentPublisherTypeFilters) {
        return syncColumnSearchList(tableApi, 3, filterValues);
    }

    function syncPublisherTypeFilterButtons(tableApi) {
        const publisherColumn = tableApi.column(3);
        const listFilter = publisherColumn.search.fixed('dtcc-list');

        if (typeof listFilter === 'function') {
            publisherTypeListFilterActive = true;
            if (publisherColumn.search()) {
                publisherColumn.search('');
                setTimeout(() => tableApi.draw(false), 0);
                return true;
            }

            const selectedFilters = PUBLISHER_TYPE_FILTERS
                .filter(filter => listFilter(filter.searchValue))
                .map(filter => filter.value);
            currentPublisherTypeFilters = new Set(selectedFilters);
            updatePublisherTypeButtonHighlight(currentPublisherTypeFilters);
            return false;
        }

        if (publisherTypeListFilterActive) {
            publisherTypeListFilterActive = false;
            currentPublisherTypeFilters = new Set();
            if (publisherColumn.search()) {
                publisherColumn.search('');
                setTimeout(() => tableApi.draw(false), 0);
                return true;
            }
        } else {
            const columnSearch = publisherColumn.search();
            currentPublisherTypeFilters = publisherTypeFiltersFromSearch(columnSearch);
            const searchPattern = publisherTypeSearchPattern(currentPublisherTypeFilters);
            if (columnSearch && columnSearch !== searchPattern) {
                publisherColumn.search(searchPattern, true, false, false);
                setTimeout(() => tableApi.draw(false), 0);
                return true;
            }
        }

        updatePublisherTypeButtonHighlight(currentPublisherTypeFilters);
        return false;
    }

    function applyPublisherTypeButtonFilter(filterValue) {
        if (filterValue === 'all') {
            currentPublisherTypeFilters = new Set();
        } else {
            currentPublisherTypeFilters = new Set(currentPublisherTypeFilters);
            if (currentPublisherTypeFilters.has(filterValue)) {
                currentPublisherTypeFilters.delete(filterValue);
            } else {
                currentPublisherTypeFilters.add(filterValue);
            }
        }
        publisherTypeListFilterActive = false;
        updatePublisherTypeButtonHighlight(currentPublisherTypeFilters);
        if (!dataTable) return;

        const publisherColumn = dataTable.column(3);
        const searchButton = publisherColumn.header().querySelector('button.dtcc-button_searchList');
        const searchListOpen = searchButton && searchButton.getAttribute('aria-expanded') === 'true';
        publisherColumn.columnControl.searchClear();
        publisherColumn.search('', false, false, false);
        if (!searchListOpen || !syncPublisherTypeSearchList(dataTable)) {
            const searchPattern = publisherTypeSearchPattern(currentPublisherTypeFilters);
            if (searchPattern) {
                publisherColumn.search(searchPattern, true, false, false);
            }
        }
        dataTable.page(0).draw('page');
    }

    // Profit status filter buttons
    $('#allPublishers').on('click', () => applyPublisherTypeButtonFilter('all'));
    PUBLISHER_TYPE_FILTERS.forEach(filter => {
        $('#' + filter.buttonId).on('click', () => applyPublisherTypeButtonFilter(filter.value));
    });

    function businessModelSearchPattern(filterValues) {
        const selectedValues = BUSINESS_MODEL_FILTERS
            .filter(filter => filterValues.has(filter.value))
            .map(filter => filter.searchValue);
        return selectedValues.length ? `^(${selectedValues.join('|')})$` : '';
    }

    function businessModelFiltersFromSearch(search) {
        if (!search) return new Set();
        if (search === '^(\\s*)$') return new Set(['Unknown']);

        const alternatives = search.match(/^\^\((.*)\)\$$/);
        const values = alternatives
            ? alternatives[1].split('|')
            : [search.replace(/^\^|\$$/g, '')];
        return new Set(values
            .map(value => businessModelFilterValue(value))
            .filter(value => BUSINESS_MODEL_FILTERS.some(filter => filter.value === value)));
    }

    function updateBusinessModelButtonHighlight(filterValues) {
        $('.business-model-button').removeClass('active');
        if (filterValues.size === 0) {
            $('#allBusinessModels').addClass('active');
            return;
        }
        filterValues.forEach(filterValue => {
            const filter = BUSINESS_MODEL_FILTERS.find(item => item.value === filterValue);
            if (filter) $('#' + filter.buttonId).addClass('active');
        });
    }

    function syncBusinessModelSearchList(tableApi, filterValues = currentBusinessModelFilters) {
        return syncColumnSearchList(tableApi, 4, filterValues);
    }

    function syncBusinessModelFilterButtons(tableApi) {
        const businessModelColumn = tableApi.column(4);
        const listFilter = businessModelColumn.search.fixed('dtcc-list');

        if (typeof listFilter === 'function') {
            businessModelListFilterActive = true;
            if (businessModelColumn.search()) {
                businessModelColumn.search('');
                setTimeout(() => tableApi.draw(false), 0);
                return true;
            }

            currentBusinessModelFilters = new Set(BUSINESS_MODEL_FILTERS
                .filter(filter => listFilter(filter.searchValue))
                .map(filter => filter.value));
        } else if (businessModelListFilterActive) {
            businessModelListFilterActive = false;
            currentBusinessModelFilters = new Set();
            if (businessModelColumn.search()) {
                businessModelColumn.search('');
                setTimeout(() => tableApi.draw(false), 0);
                return true;
            }
        } else {
            currentBusinessModelFilters = businessModelFiltersFromSearch(businessModelColumn.search());
            const searchPattern = businessModelSearchPattern(currentBusinessModelFilters);
            if (businessModelColumn.search() && businessModelColumn.search() !== searchPattern) {
                businessModelColumn.search(searchPattern, true, false, true);
                setTimeout(() => tableApi.draw(false), 0);
                return true;
            }
        }

        updateBusinessModelButtonHighlight(currentBusinessModelFilters);
        return false;
    }

    function applyBusinessModelFilter(filterValue) {
        if (filterValue === 'all') {
            currentBusinessModelFilters = new Set();
        } else {
            currentBusinessModelFilters = new Set(currentBusinessModelFilters);
            if (currentBusinessModelFilters.has(filterValue)) {
                currentBusinessModelFilters.delete(filterValue);
            } else {
                currentBusinessModelFilters.add(filterValue);
            }
        }
        businessModelListFilterActive = false;
        updateBusinessModelButtonHighlight(currentBusinessModelFilters);
        if (!dataTable) return;

        const businessModelColumn = dataTable.column(4);
        const searchButton = businessModelColumn.header().querySelector('button.dtcc-button_searchList');
        const searchListOpen = searchButton && searchButton.getAttribute('aria-expanded') === 'true';
        businessModelColumn.columnControl.searchClear();
        businessModelColumn.search('', false, false, false);
        if (!searchListOpen || !syncBusinessModelSearchList(dataTable)) {
            const searchPattern = businessModelSearchPattern(currentBusinessModelFilters);
            if (searchPattern) {
                businessModelColumn.search(searchPattern, true, false, true);
            }
        }
        dataTable.page(0).draw('page');
    }

    $('#allBusinessModels').on('click', () => applyBusinessModelFilter('all'));
    BUSINESS_MODEL_FILTERS.forEach(filter => {
        $('#' + filter.buttonId).on('click', () => applyBusinessModelFilter(filter.value));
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
            bar.attr('tabindex', '0').attr('role', 'img').attr('aria-label', bar.attr('title'));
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
        const businessModelColumn = tableApi.column(4);
        businessModelColumn.search('');
        const businessModelListFilter = businessModelColumn.search.fixed('dtcc-list');
        if (typeof businessModelListFilter === 'function') {
            businessModelColumn.search.fixed('dtcc-list', '');
        }
        const allRows = tableApi.rows({search: 'applied'}).data().toArray();
        if (typeof businessModelListFilter === 'function') {
            businessModelColumn.search.fixed('dtcc-list', businessModelListFilter);
        }

        if (!publisherTypeListFilterActive && currentPublisherTypeFilters.size > 0) {
            tableApi.column(3).search(publisherTypeSearchPattern(currentPublisherTypeFilters), true, false, false);
        }
        if (!businessModelListFilterActive && currentBusinessModelFilters.size > 0) {
            businessModelColumn.search(businessModelSearchPattern(currentBusinessModelFilters), true, false, true);
        }

        let publisherConsidered = 0;
        let businessConsidered = 0;

        const publisherTypeCounts = {'For-profit': 0, 'Non-profit': 0, 'University Press': 0, 'Predatory For-profit': 0, 'Unknown': 0};
        const businessModelCounts = {'Gold OA': 0, 'Diamond OA': 0, 'Hybrid': 0, 'Subscription': 0, 'S2O': 0, 'Unknown': 0};

        allRows.forEach((row) => {
            if (!rowPassesApcAndField(row)) return;

            const publisherType = publisherTypeFilterValue(row && row[3] ? String(row[3]) : '');
            const businessModel = businessModelFilterValue(row && row[4] ? String(row[4]) : '');

            const matchesBM = matchesBusinessModelFilter(row, currentBusinessModelFilters);
            const matchesPub = matchesPublisherFilter(row, currentPublisherTypeFilters);

            if (matchesBM) {
                publisherConsidered++;
                if (Object.prototype.hasOwnProperty.call(publisherTypeCounts, publisherType)) {
                    publisherTypeCounts[publisherType]++;
                }
            }

            if (matchesPub) {
                businessConsidered++;
                if (Object.prototype.hasOwnProperty.call(businessModelCounts, businessModel)) {
                    businessModelCounts[businessModel]++;
                }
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
                if (currentBusinessModelFilters.has(btn.key)) {
                    currentBusinessModelFilters = new Set();
                    businessModelListFilterActive = false;
                    updateBusinessModelButtonHighlight(currentBusinessModelFilters);
                    businessModelColumn.columnControl.searchClear();
                    businessModelColumn.search('');
                    setTimeout(() => tableApi.page(0).draw('page'), 0);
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
                    if (!journalSourceData.some(entry => activeSources.has(entry.source))) return false;
                    for (const colIndex of sourceFilteredColumns) {
                        const selected = getColumnSourceSelection(colIndex);
                        const entries = row.__sourceData[colIndex] || [];
                        if (!entries.some(entry => entry.source && entry.value !== '' &&
                            selected.has(entry.source) && activeSources.has(entry.source))) {
                            return false;
                        }
                    }
                    return true;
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
                const buildColumnControlContent = (searchListOptions = null) => [
                    'order',
                    {
                        extend: 'dropdown',
                        text: '<i class="fa-solid fa-droplet"></i> Sources',
                        className: 'columnSourceFilter',
                        content: [{
                            extend: 'columnSourceFilter',
                            sources: allDataSources,
                            title: 'Display source'
                        }]
                    },
                    {
                        extend: 'dropdown',
                        icon: 'search',
                        className: 'searchList',
                        content: [{
                            extend: 'searchList',
                            orthogonal: 'filter',
                            title: 'Filter by value',
                            ...(searchListOptions ? {options: searchListOptions} : {})
                        }]
                    }
                ];

                console.time('DataTable initialization');
                $('#journalTable').show();
                dataTable = $('#journalTable').DataTable({
                    data: tableData,
                    scrollX: true,
                    paging: true,
                    pageLength: 1000,
                    lengthMenu: [1000, 2500, 5000, 10000],
                    search: {
                        smart: true,
                        regex: false,
                        caseInsensitive: true,
                        search: currentSearch
                    },
                    columnControl: buildColumnControlContent(),
                    ordering: {
                        indicators: false,
                        handler: false
                    },
                    info: true,
                    dom: '<"top-row"Bflip>rt<"bottom-row"lp><"clear">',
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
                            extend: 'collection',
                            className: 'buttons-download',
                            text: '<i class="fas fa-download"></i> Download',
                            autoClose: true,
                            buttons: [
                                {
                                    extend: 'csvHtml5',
                                    text: 'TSV',
                                    title: 'SciTLAS',
                                    extension: '.tsv',
                                    fieldSeparator: '\t',
                                    exportOptions: {columns: ':visible'}
                                },
                                {
                                    extend: 'csvHtml5',
                                    text: 'CSV',
                                    title: 'SciTLAS',
                                    exportOptions: {columns: ':visible'}
                                }
                            ]
                        },
                        {
                            extend: 'colvis',
                            text: '<i class="fas fa-columns"></i> Show/Hide more columns',
                            buttons: allHeadersText.map(function (header, index) {
                                const mandatory = mandatoryHeaders.has(header);
                                return {
                                    extend: 'columnVisibility',
                                    columns: index,
                                    columnText: function (dt, columnIndex) {
                                        return allHeadersText[columnIndex];
                                    },
                                    enabled: !mandatory,
                                    ...(mandatory ? {attr: {'aria-disabled': 'true', title: 'This column is always visible'}} : {})
                                };
                            }),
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
                                sourceFilteredColumns.clear();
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
                                currentPublisherTypeFilters = new Set();
                                publisherTypeListFilterActive = false;
                                currentBusinessModelFilters = new Set();
                                businessModelListFilterActive = false;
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
                    columnDefs: [
                        {
                            targets: 3,
                            columnControl: {target: 0, content: buildColumnControlContent(PUBLISHER_TYPE_SEARCH_LIST_OPTIONS)}
                        },
                        {
                            targets: 4,
                            columnControl: {target: 0, content: buildColumnControlContent(BUSINESS_MODEL_SEARCH_LIST_OPTIONS)}
                        },
                        // Force plain string type: the journal column contains
                        // HTML spans, which makes DataTables auto-detect the
                        // 'html-utf8' type and sort via localeCompare on the
                        // display render (~7s for 46k rows). Plain string
                        // sorting on the raw data is much faster.
                        {targets: '_all', type: 'string'},
                        {
                            targets: '_all',
                            render: function (data, type, row, meta) {
                                if (type === 'filter' && meta.col === 3) {
                                    return publisherTypeFilterValue(data);
                                }
                                if (type === 'filter' && meta.col === 4) {
                                    return businessModelFilterValue(data);
                                }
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

                        $row[0].className = $row[0].className.replace(/\b(predatory-for-profit-row|for-profit-row|for-profit-society-run-row|university-press-row|university-press-society-run-row|non-profit-row)\b/g, '').trim();
                        if (!publisherType) return;

                        if (publisherTypeFilterValue(publisherType) === 'Predatory For-profit') {
                            $row.addClass('predatory-for-profit-row');
                        } else if (publisherType === 'For-profit') {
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
                        if (syncPublisherTypeFilterButtons(table) || syncBusinessModelFilterButtons(table)) {
                            console.timeEnd('drawCallback');
                            return;
                        }
                        refreshHistogramFromTable(table);
                        refreshCountsFromTable(table);
                        // Highlight the search icon of columns that have an
                        // active searchList filter (fixed 'dtcc-list' search).
                        table.columns().every(function (index) {
                            var th = this.header();
                            var searchBtn = th.querySelector('button.dtcc-button_searchList');
                            if (searchBtn) {
                                var hasColumnSearch = !!this.search() ||
                                    !!this.search.fixed('dtcc-list') ||
                                    !!this.search.fixed('dtcc');
                                searchBtn.classList.toggle('dtcc-filter-active', hasColumnSearch);
                            }
                            // Highlight the Sources (droplet) icon when the
                            // column's source filter changes the effective source set.
                            var sourceBtn = th.querySelector('button.dtcc-button_columnSourceFilter');
                            if (sourceBtn) {
                                var colSources = perColumnSourceFilters[index];
                                var baselineSources = index === 1 ? activeFieldSources : activeSources;
                                var effectiveColumnSources = index === 1
                                    ? colSources
                                    : colSources && new Set(
                                        Array.from(colSources).filter(source => activeSources.has(source))
                                    );
                                var hasSourceFilter = effectiveColumnSources instanceof Set &&
                                    (effectiveColumnSources.size !== baselineSources.size ||
                                        Array.from(effectiveColumnSources).some(source => !baselineSources.has(source)));
                                sourceBtn.classList.toggle('dtcc-filter-active', hasSourceFilter || sourceFilteredColumns.has(index));
                            }
                        });
                        console.timeEnd('drawCallback');
                    },
                    initComplete: function () {
                        console.timeEnd('DataTable initialization');
                        console.time('initComplete callback');
                        var table = this.api();

                        $('.dt-input').attr('placeholder', 'Search terms...');
                        $('#tableSearch').empty().append($('#journalTable_wrapper .dt-search'));
                        $('#tableSearch input').attr('aria-label', 'Search journals');

                        const scrollBody = table.table().node().closest('.dt-scroll-body');
                        const topScroll = document.createElement('div');
                        const scrollTrack = document.createElement('div');
                        topScroll.className = 'table-scrollbar';
                        topScroll.setAttribute('tabindex', '0');
                        topScroll.setAttribute('role', 'region');
                        topScroll.setAttribute('aria-label', 'Scroll table horizontally');
                        topScroll.appendChild(scrollTrack);
                        scrollBody.closest('.dt-scroll').before(topScroll);
                        topScroll.addEventListener('scroll', () => { scrollBody.scrollLeft = topScroll.scrollLeft; });
                        scrollBody.addEventListener('scroll', () => { topScroll.scrollLeft = scrollBody.scrollLeft; });
                        const scrollObserver = new ResizeObserver(() => {
                            scrollTrack.style.width = scrollBody.scrollWidth + 'px';
                            topScroll.hidden = scrollBody.scrollWidth <= scrollBody.clientWidth;
                        });
                        scrollObserver.observe(scrollBody);
                        scrollObserver.observe(table.table().node());
                        table.on('destroy.dt', () => {
                            scrollObserver.disconnect();
                            topScroll.remove();
                        });

                        // Sync publisher and business model filter buttons with restored state
                        syncPublisherTypeFilterButtons(table);
                        const publisherSearchButton = table.column(3).header()
                            .querySelector('button.dtcc-button_searchList');
                        if (publisherSearchButton) {
                            publisherSearchButton.addEventListener('click', () => {
                                setTimeout(() => syncPublisherTypeSearchList(table), 0);
                            });
                        }
                        const businessModelSearchButton = table.column(4).header()
                            .querySelector('button.dtcc-button_searchList');
                        if (businessModelSearchButton) {
                            businessModelSearchButton.addEventListener('click', () => {
                                setTimeout(() => syncBusinessModelSearchList(table), 0);
                            });
                        }

                        syncBusinessModelFilterButtons(table);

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

                        table.columns.adjust();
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
    let modalOpener = null;

    function openModal(modal) {
        modalOpener = document.activeElement;
        modal.addClass('show');
        $('body').css('overflow', 'hidden');
        if (modal.attr('role') === 'dialog') {
            modal.find('.close-modal').first().trigger('focus');
        }
    }

    function closeModal() {
        $('.modal').removeClass('show');
        $('body').css('overflow', '');
        if (modalOpener) modalOpener.focus();
        modalOpener = null;
    }

    $(document).on('click', '.modal-trigger', function (e) {
        e.stopPropagation();
        const modalId = $(this).attr('data-modal');
        if (modalId) {
            const modal = $('#' + modalId);
            if (modal.length) {
                e.preventDefault();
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
        if (event.key === 'Tab') {
            const dialog = $('.modal.show[role="dialog"]');
            if (!dialog.length) return;
            const focusable = dialog.find('a[href], button:not([disabled])');
            const first = focusable.first()[0];
            const last = focusable.last()[0];
            if (event.shiftKey && document.activeElement === first) {
                event.preventDefault();
                last.focus();
            } else if (!event.shiftKey && document.activeElement === last) {
                event.preventDefault();
                first.focus();
            }
        }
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