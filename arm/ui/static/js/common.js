/*jshint multistr: true */
/*jshint esversion: 6 */
/*global $:false, jQuery:false, escapeHtml:false */
/* jshint node: true */
/* jshint strict: false */

const MODEL_ID = "#exampleModal";
const DB_SUCCESS_BTN_ID = "#save-get-success";
const DB_FAIL_BTN_ID = "#save-get-failed";
const MSG_1_ID = "#message1 .alert-heading";
const SEARCH_BOX_ID = "#searchquery";
const MODAL_TITLE = ".modal-title";
const CARD_DECK = "#jobGrid";
const SUCCESS_CLASS = "alert-success";
const MODAL_FOOTER = ".modal-footer";

// Circumference of the progress track in the disc ring (r = 36)
const DISC_TRACK = 226.19;

const STATUS_LABELS = {
    active: "Starting",
    ripping: "Ripping",
    info: "Reading disc",
    waiting: "Waiting",
    waiting_transcode: "Queued to transcode",
    transcoding: "Transcoding",
    success: "Done",
    fail: "Failed",
};

/**
 * True when the api gave us a real value, not a stringified None/N/A
 * @param value
 * @returns {boolean}
 */
function hasValue(value) {
    return value !== undefined && value !== null && value !== "" && value !== "None" && value !== "N/A" && value !== "-1";
}

function statusLabel(status) {
    return STATUS_LABELS[status] || (hasValue(status) ? status.charAt(0).toUpperCase() + status.slice(1) : "Unknown");
}

/**
 * Status pill markup
 * @param {String} status   job.status
 * @param {String} id       element id, so jobRefresh can update it
 */
function statusPill(status, id) {
    const idAttr = id ? `id="${id}"` : "";
    return `<span class="status" ${idAttr} data-status="${escapeHtml(status)}" title="${escapeHtml(status)}">${escapeHtml(statusLabel(status))}</span>`;
}

/**
 * The disc ring: a disc whose data area fills as the job progresses.
 * With no percentage the ring spins while the drive works.
 * @param {String} status   job.status
 * @param {Number|null} pct 0-100, or null when unknown
 * @param {String} id       element id prefix
 */
function discRing(status, pct, id) {
    const known = pct !== null && pct !== undefined && !Number.isNaN(Number(pct));
    const value = known ? Math.max(0, Math.min(100, Number(pct))) : 0;
    const offset = known ? DISC_TRACK * (1 - value / 100) : 0;
    const label = known ? `${Math.round(value)}%` : "";
    const idAttr = id ? `id="${id}"` : "";
    const nowAttr = known ? `aria-valuenow="${value}"` : "";
    return `<div class="disc${known ? "" : " indeterminate"}" ${idAttr} data-status="${escapeHtml(status)}"
                 role="progressbar" aria-valuemin="0" aria-valuemax="100" ${nowAttr}
                 aria-label="${known ? `${Math.round(value)} percent` : "Working"}">
        <svg viewBox="0 0 100 100" aria-hidden="true">
            <circle class="disc-face" cx="50" cy="50" r="48"/>
            <circle class="disc-groove" cx="50" cy="50" r="44"/>
            <circle class="disc-track" cx="50" cy="50" r="36"/>
            <circle class="disc-burn" cx="50" cy="50" r="36" stroke-dasharray="${DISC_TRACK}" stroke-dashoffset="${offset}"/>
            <circle class="disc-hub" cx="50" cy="50" r="17"/>
            <circle class="disc-hole" cx="50" cy="50" r="6"/>
        </svg>
        <span class="disc-label">${label}</span>
    </div>`;
}

function getRipperName(job, idsplit) {
    let ripperName;
    if (job.ripper) {
        ripperName = job.ripper;
    } else {
        if (idsplit[0] === "0") {
            ripperName = "Local";
        } else {
            ripperName = "";
        }
    }
    return ripperName;
}

function titleManual(job) {
    let title = "Untitled disc";
    if (hasValue(job.title_manual)) {
        title = job.title_manual;
    } else if (hasValue(job.title)) {
        title = job.title;
    }
    return hasValue(job.year) ? `${title} (${job.year})` : title;
}

function posterSrc(job) {
    if (hasValue(job.poster_url)) {
        return job.poster_url;
    }
    return job.video_type === "Music" ? "/static/img/poster-music.svg" : "/static/img/poster-blank.svg";
}

function posterCheck(job) {
    return `<img id="jobId${job.job_id}_poster_url" alt="" loading="lazy" src="${escapeHtml(posterSrc(job))}">`;
}

/**
 * Progress section: disc ring plus the encoder readout. Empty when the job has nothing to report.
 * @param job
 * @returns {string}
 */
function progressSection(job) {
    const rippingWithProgress = job.status === "ripping" && hasValue(job.stage) && hasValue(job.progress);
    const reporting = job.status === "transcoding" || rippingWithProgress || (job.disctype === "music" && hasValue(job.stage));
    const working = ["ripping", "transcoding", "info", "active"].includes(job.status);
    if (!reporting && !working) {
        return "";
    }
    const pct = hasValue(job.progress) ? Number.parseFloat(job.progress) : null;
    let x = discRing(job.status, pct, `jobId${job.job_id}_disc`);
    x += `<div class="readout">`;
    x += `<div class="stage" id="jobId${job.job_id}_stage">${escapeHtml(reporting ? stageText(job) : statusLabel(job.status))}</div>`;
    x += `<div class="eta" id="jobId${job.job_id}_eta">${escapeHtml(etaText(job.eta))}</div>`;
    x += `<div class="fps" id="jobId${job.job_id}_fps">${fpsText(job)}</div>`;
    x += `</div>`;
    return x;
}

/**
 * HandBrake reports "00h21m14s"; show "21m 14s left"
 * @param eta
 * @returns {string}
 */
function etaText(eta) {
    if (!hasValue(eta) || eta === "Unknown") {
        return "";
    }
    const m = /^(\d+)h(\d+)m(\d+)s$/.exec(String(eta));
    if (!m) {
        return `${eta} left`;
    }
    const h = Number.parseInt(m[1], 10);
    const min = Number.parseInt(m[2], 10);
    const sec = Number.parseInt(m[3], 10);
    if (h > 0) {
        return `${h}h ${min}m left`;
    }
    return min > 0 ? `${min}m ${sec}s left` : `${sec}s left`;
}

/**
 * What the drive or encoder is doing right now
 * @param job
 * @returns {string}
 */
function stageText(job) {
    if (!hasValue(job.stage) || /^\d{6,}$/.test(job.stage)) {
        return statusLabel(job.status);
    }
    if (/^\d+ of \d+$/.test(job.stage)) {
        return `${statusLabel(job.status)}, task ${job.stage}`;
    }
    return job.stage;
}

function fpsText(job) {
    if (!hasValue(job.cur_fps)) {
        return "";
    }
    const avg = hasValue(job.avg_fps) ? ", avg " + escapeHtml(job.avg_fps) : "";
    return `${escapeHtml(job.cur_fps)} fps${avg}`;
}

function factValue(value) {
    if (value === true || value === "True") {
        return "Yes";
    }
    if (value === false || value === "False") {
        return "No";
    }
    return value;
}

function fact(id, label, value) {
    value = factValue(value);
    const idAttr = id ? `id="${id}"` : "";
    return `<div><dt>${label}</dt><dd ${idAttr}>${hasValue(value) ? escapeHtml(value) : "Not set"}</dd></div>`;
}

function startedText(job) {
    const d = new Date(Date.parse(job.start_time));
    if (Number.isNaN(d.getTime())) {
        return "";
    }
    const date = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
    return `${date} ${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
}

function factsList(job, idsplit) {
    const p = `jobId${job.job_id}`;
    let x = `<dl class="facts">`;
    x += fact(`${p}_video_type`, "Type", job.video_type);
    x += fact(`${p}_devpath`, "Drive", job.devpath);
    x += fact(null, "Started", startedText(job));
    let runTime = "Running";
    if (hasValue(job.job_length)) {
        runTime = job.job_length;
    } else if (["success", "fail"].includes(job.status)) {
        runTime = "Not recorded";
    }
    x += fact(null, "Run time", runTime);
    if (job.config && typeof job.config === "object") {
        x += fact(`${p}_RIPMETHOD`, "Rip method", job.config.RIPMETHOD);
        x += fact(`${p}_MAINFEATURE`, "Main feature only", job.config.MAINFEATURE);
        x += fact(`${p}_MINLENGTH`, "Min length (s)", job.config.MINLENGTH);
        x += fact(`${p}_MAXLENGTH`, "Max length (s)", job.config.MAXLENGTH);
    }
    const ripper = getRipperName(job, idsplit);
    if (ripper && ripper !== "Local") {
        x += fact(`${p}_RIPPER`, "Ripper", ripper);
    }
    x += `</dl>`;
    return x;
}

function musicCheck(job, idsplit) {
    if (job.video_type === "Music") {
        return "";
    }
    return `<a href="titlesearch?job_id=${idsplit[1]}" class="btn btn-secondary btn-sm">Search title</a>
            <a href="customTitle?job_id=${idsplit[1]}" class="btn btn-secondary btn-sm">Set title</a>
            <a href="changeparams?config_id=${idsplit[1]}" class="btn btn-secondary btn-sm">Rip settings</a>`;
}

function actionButtons(job, idsplit, mode) {
    const id = idsplit[1];
    const log = encodeURIComponent(job.logfile || "");
    if (mode === "database") {
        return `<div class="job-actions">
            <button type="button" class="btn btn-secondary btn-sm" data-toggle="modal" data-target="#exampleModal" data-type="log"
                    data-jobid="${id}" data-href="json?logfile=${log}&mode=full&job=${id}">Show log</button>
            <button type="button" class="btn btn-secondary btn-sm" data-toggle="modal" data-target="#exampleModal" data-type="fixperms"
                    data-jobid="${id}" data-href="json?mode=fixperms&job=${id}">Fix permissions</button>
            <button type="button" class="btn btn-quiet-danger btn-sm push" data-toggle="modal" data-target="#exampleModal" data-type="abandon"
                    data-jobid="${id}" data-href="json?job=${id}&mode=abandon">Abandon</button>
            <button type="button" class="btn btn-quiet-danger btn-sm" data-toggle="modal" data-target="#exampleModal" data-type="delete"
                    data-jobid="${id}" data-href="json?job=${id}&mode=delete">Delete</button>
        </div>`;
    }
    // Buttons only work against the local ARM, so hide them for jobs from child servers
    if (idsplit[0] !== "0") {
        return "";
    }
    return `<div class="job-actions">
        <a href="logs?logfile=${log}&mode=full" class="btn btn-primary btn-sm">View log</a>
        ${musicCheck(job, idsplit)}
        <button type="button" class="btn btn-secondary btn-sm" data-toggle="modal" data-target="#exampleModal" data-type="fixperms"
                data-jobid="${id}" data-href="json?mode=fixperms&job=${id}">Fix permissions</button>
        <button type="button" class="btn btn-quiet-danger btn-sm push" data-toggle="modal" data-target="#exampleModal" data-type="abandon"
                data-jobid="${id}" data-href="json?job=${id}&mode=abandon">Abandon</button>
    </div>`;
}

/**
 * Build a job card
 * @param job               job object from the json api
 * @param {boolean} authenticated  show the action buttons
 * @param {Object} opts     {actions: "database"} for the database page action set
 * @returns {string}
 */
function addJobItem(job, authenticated, opts) {
    opts = opts || {};
    // Local server or remote: home page ids are "<server>_<job>", database ids are plain
    const idsplit = String(job.job_id).split("_");
    if (idsplit[1] === undefined) {
        idsplit[1] = idsplit[0];
        idsplit[0] = "0";
    }
    const base = job.server_url ? job.server_url : "";
    const detail = `${base}/jobdetail?job_id=${idsplit[1]}`;
    const labelLine = hasValue(job.label) ? '<p class="job-sub">Disc label ' + escapeHtml(job.label) + "</p>" : "";
    const statusId = `jobId${job.job_id}_status`;
    let x = `<article class="job" id="jobId${job.job_id}" data-status="${escapeHtml(job.status)}">`;
    x += `<a class="job-poster${job.video_type === "Music" ? " square" : ""}" href="${detail}" tabindex="-1" aria-hidden="true">${posterCheck(job)}</a>`;
    x += `<div class="job-main">`;
    x += `<header class="job-head"><div>
            <h3 class="job-title"><a href="${detail}" id="jobId${job.job_id}_header">${escapeHtml(titleManual(job))}</a></h3>
            ${labelLine}
          </div>${statusPill(job.status, statusId)}</header>`;
    x += `<div class="job-progress" id="jobId${job.job_id}_progress_section">${progressSection(job)}</div>`;
    x += factsList(job, idsplit);
    if (authenticated === true) {
        x += actionButtons(job, idsplit, opts.actions);
    }
    x += `</div></article>`;
    return x;
}

function updateModal(modal, modalTitle = "", modalBody = "") {
    let confirm;
    let danger = false;
    switch (actionType) {
        case "abandon":
            modalTitle = "Abandon this job?";
            modalBody = "ARM stops working on this disc and marks the job as failed. An abandoned job cannot be restarted.";
            confirm = "Abandon job";
            danger = true;
            break;
        case "delete":
            modalTitle = "Delete this job?";
            modalBody = "The job and its tracks are removed from the database. Ripped files stay on disk. This cannot be undone.";
            confirm = "Delete job";
            danger = true;
            break;
        case "fixperms":
            modalTitle = "Fix folder permissions?";
            modalBody = "ARM applies the CHMOD and CHOWN values from arm.yaml to this job's output folder. If it fails, set them by hand on the host.";
            confirm = "Fix permissions";
            break;
        case "search":
            modalTitle = "Search the database";
            modalBody = `<label for="searchquery">Title</label>
                       <input type="search" class="form-control" id="searchquery" name="searchquery" placeholder="At least 3 characters" value="">
                       <div id="validationServer03Feedback" class="invalid-feedback">Type at least 3 characters.</div>`;
            confirm = "Search";
            break;
        case "log":
            modalTitle = "Show this job's log?";
            modalBody = "The log replaces the job list on this page.";
            confirm = "Show log";
            break;
        default:
            modalTitle = "Leave this page?";
            modalBody = "The log opens on a new page.";
            confirm = "Open log";
    }
    modal.find(".modal-title").text(modalTitle);
    modal.find(".modal-body").html(modalBody);
    modal.find("#save-yes").text(confirm).toggleClass("btn-danger", danger).toggleClass("btn-primary", !danger);
    modal.find("#save-no").text("Cancel");
}


function hideModal() {
    $('#exampleModal').modal('hide');
    $('#message1').removeClass('d-none');
    $('#message2').addClass('d-none');
    $('#message3').addClass('d-none');
}

function pingReadNotify(toastId) {
    $.ajax({
        url: "/json?mode=read_notification&notify_id=" + toastId,
        type: "get",
        timeout: 2000,
        success: function (data) {
            console.log(data)
        }
    });
}

function addToast(title, body, toastId) {
    // Get the toast timeout from UISettings
    const toast_timeout = getNotifyTimeout();

    const toast = `<div id="toast${toastId}" class="toast" role="status" aria-live="polite" aria-atomic="true" data-autohide="true" data-animation="true" data-delay="${Number.parseInt(toast_timeout, 10)}">
        <div class="toast-header">
            <strong class="mr-auto">${escapeHtml(title)}</strong>
            <small class="text-muted">Just now</small>
            <button type="button" class="ml-2 close" data-dismiss="toast" aria-label="Dismiss">
                <span aria-hidden="true">&times;</span>
            </button>
        </div>
        <div class="toast-body">${escapeHtml(body)}</div>
    </div>`;
    $("#toastHolder").append(toast);
    const newToast = $(`#toast${toastId}`);
    newToast.toast('show');
    newToast.on('hidden.bs.toast', function () {
        pingReadNotify(toastId);
        newToast.remove();
    });
}

// Get the toast timeout settings from UI Settings via JSON
function getNotifyTimeout() {
    // initilise notify and set a default of 6.5 seconds
    let notify = 6500;

    $.ajax({
        url: "/json?mode=notify_timeout",
        type: "get",
        timeout: 2000,
        success: function (data) {
            notify = data.notify_timeout;
        }
    });

    return notify;
}
