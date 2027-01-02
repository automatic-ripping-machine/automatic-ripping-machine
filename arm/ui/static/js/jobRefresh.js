/*jshint multistr: true */
/*jshint esversion: 6 */
/*global $:false, jQuery:false */
/* jshint node: true */
/* jshint strict: false */


let hrrref = "";
let activeJob = null;
let actionType = null;
var activeServers = [];
var activeJobs = [];

$(document).ready(function () {
    pushChildServers();
    refreshJobs();

    $("#save-yes").bind("click", function () {
        console.log(hrrref);
        if (hrrref !== "") {
            // Add the spinner to let them know we are loading
            $("#m-body").append("<div class=\"d-flex justify-content-center\"><div class=\"spinner-border\" role=\"status\">" +
                                "<span class=\"sr-only\">Loading...</span></div></div>");
            $.get(hrrref, function (data) {
                console.log(data.success);
                console.log("#jobId" + activeJob);
                if (data.success && data.mode === "abandon") {
                    $("#jobId0_" + activeJob).remove();
                    updateJobCount();
                    $("#message1 .alert-heading").text("Job abandoned");
                    $(MODEL_ID).modal("toggle");
                    $("#message1").removeClass("d-none");
                    setTimeout(
                        function () {
                            $("#message1").addClass("d-none");
                        },
                        5000
                    );
                }
            }, "json");
        }
    });
    $("#save-no").bind("click", function () {
        $(MODEL_ID).modal("toggle");
    });
    $(MODEL_ID).on("show.bs.modal", function (event) {
        const button = $(event.relatedTarget); // Button that triggered the modal
        actionType = button.data("type"); // Extract info from data-* attributes
        hrrref = button.data("href");
        activeJob = button.data("jobid");
        const modal = $(this);
        updateModal(modal);
    });
});

/**
 * Function to update the current progress
 * Rebuilds the progress section when it appears or disappears, otherwise
 * moves the disc ring and readout in place so nothing flickers.
 * @param    {Class} job    current job
 * @param    {Class} oldJob    Copy of old job
 */
function updateProgress(job, oldJob) {
    const section = document.getElementById(`jobId${job.job_id}_progress_section`);
    if (!section) {
        return;
    }
    const fresh = progressSection(job);
    const disc = document.getElementById(`jobId${job.job_id}_disc`);
    const knownNow = hasValue(job.progress);
    const knownBefore = disc && !disc.classList.contains("indeterminate");
    if (fresh === "" || !disc || knownNow !== knownBefore || job.status !== oldJob.status) {
        section.innerHTML = fresh;
        return;
    }
    if (knownNow && (job.progress !== oldJob.progress || job.progress_round !== oldJob.progress_round)) {
        const pct = Math.max(0, Math.min(100, Number.parseFloat(job.progress)));
        const burn = disc.querySelector(".disc-burn");
        if (burn) {
            burn.setAttribute("stroke-dashoffset", String(DISC_TRACK * (1 - pct / 100)));
        }
        disc.setAttribute("aria-valuenow", String(pct));
        disc.setAttribute("aria-label", `${Math.round(pct)} percent`);
        disc.querySelector(".disc-label").textContent = `${Math.round(pct)}%`;
    }
    setText(`jobId${job.job_id}_stage`, stageText(job));
    setText(`jobId${job.job_id}_eta`, etaText(job.eta));
    const fps = document.getElementById(`jobId${job.job_id}_fps`);
    if (fps) {
        fps.innerHTML = fpsText(job);
    }
}

/**
 * Set an element's text only when it changed
 * @param {String} id element id
 * @param value new text
 */
function setText(id, value) {
    const el = document.getElementById(id);
    const text = hasValue(value) || value === "" ? String(value) : "Not set";
    if (el && el.textContent !== text) {
        el.textContent = text;
    }
}

/**
 * Checks if current job needs a stage/progress bar added
 * This is enabled for music discs to enable current ripping track in job.stage
 * @param job current job
 * @returns {boolean} True if job is transcoding or disc is an audio disc
 */
function checkTranscodeStatus(job) {
    let status = false;
    // HandBrake has the disc/files and should be outputting stage and eta
    if (job.status === "transcoding") {
        status = true;
    }
    // MakeMKV has the disc and should be outputting stage and eta
    if (job.status === "ripping" && job.stage !== "" && job.progress) {
        status = true;
    }
    // abcde is ripping the audio disc and is outputting stage and eta
    if (job.disctype === "music" && job.stage !== "") {
        status = true;
    }
    return status;
}

/**
 * Function to check and update the job values
 * @param {jQuery} item    Dom item to update
 * @param {Class} _job    Current job
 * @param {String} _keyString    kept for callers, the label lives in the markup now
 * @param itemContents    item of job class to update
 */
function updateContents(item, _job, _keyString, itemContents) {
    if (item[0] === undefined) {
        return false;
    }
    const value = factValue(itemContents);
    const text = hasValue(value) ? String(value) : "Not set";
    if (item[0].textContent !== text) {
        item[0].textContent = text;
    }
    return true;
}

/**
 * Function that goes through the whole job card and updates outdated values
 * @param {Class} oldJob    Old job used to compare against fresh job from api
 * @param {Class} job     Fresh job pulled from api
 */
function updateJobItem(oldJob, job) {
    const card = document.getElementById(`jobId${job.job_id}`);
    if (!card) {
        return;
    }
    setText(`jobId${job.job_id}_header`, titleManual(job));
    const poster = document.getElementById(`jobId${job.job_id}_poster_url`);
    const src = posterSrc(job);
    if (poster && poster.getAttribute("src") !== src) {
        poster.setAttribute("src", src);
    }
    if (job.status !== oldJob.status) {
        card.dataset.status = job.status;
        const pill = document.getElementById(`jobId${job.job_id}_status`);
        if (pill) {
            pill.dataset.status = job.status;
            pill.title = job.status;
            pill.textContent = statusLabel(job.status);
        }
    }
    updateContents($(`#jobId${job.job_id}_devpath`), job, "Drive", job.devpath);
    updateContents($(`#jobId${job.job_id}_video_type`), job, "Type", job.video_type);
    updateProgress(job, oldJob);
    if (job.config && typeof job.config === "object") {
        updateContents($(`#jobId${job.job_id}_RIPMETHOD`), job, "Rip Method", job.config.RIPMETHOD);
        updateContents($(`#jobId${job.job_id}_MAINFEATURE`), job, "Main Feature", job.config.MAINFEATURE);
        updateContents($(`#jobId${job.job_id}_MINLENGTH`), job, "Min Length", job.config.MINLENGTH);
        updateContents($(`#jobId${job.job_id}_MAXLENGTH`), job, "Max Length", job.config.MAXLENGTH);
    }
}

/**
 * Removes a job from the card deck
 * @param {Class} job
 */
function removeJobItem(job) {
    $("#jobId" + job.job_id).remove();
}

/**
 * Function that runs after ajax request completes successfully
 * Will check for inactive jobs and then remove them
 * Then sorts the jobs in ascending order
 */
function refreshJobsComplete() {
    // Loop through all active jobs and remove any that have finished
    // Notes: This breaks when arm child servers are added
    $.each(activeJobs, function (index, job) {
        if (typeof (job) !== "undefined" && !job.active) {
            console.log("Job isn't active:" + job.job_id.split("_")[1]);
            console.log(job)
            removeJobItem(job);
            activeJobs.splice(index, 1);
        }
    });

    sortJobList();
    updateJobCount();
}

/**
 * Keep job cards in id order. Cards are only moved when the order is actually wrong:
 * moving a node restarts its CSS animations, which made the spinning disc jump on
 * every poll.
 */
function sortJobList() {
    const list = document.getElementById("joblist");
    if (!list) {
        return;
    }
    const current = Array.from(list.children).filter((el) => el.classList.contains("job"));
    const sorted = current.slice().sort((a, b) => {
        if (a.id === b.id) {
            return 0;
        }
        return a.id < b.id ? -1 : 1;
    });
    if (sorted.every((el, i) => el === current[i])) {
        return;
    }
    sorted.forEach((el) => list.appendChild(el));
}

/**
 * Show the empty state when nothing is ripping, and keep the count in the heading current
 */
function updateJobCount() {
    const count = $("#joblist > .job").length;
    $("#jobCount").text(count || "");
    $("#jobsEmpty").prop("hidden", count > 0);
}

/**
 * Function to check for active jobs from the return from api
 * *** This doesn't work as it should when arm has child links
 * @param data returned data from ajax
 * @param serverIndex current server index count (added to the front of job id's)
 */
function checkActiveJobs(data, serverIndex) {
    // Loop through each active job
    $.each(activeJobs, function (AJIndex) {
        // Turn off job active and re-enable it later if we find it
        activeJobs[AJIndex].active = false;
        // Loop through each result and search for our active job
        $.each(data.results, function (_index, job) {
            console.log(`Looking for ${activeJobs[AJIndex].job_id}!==${serverIndex}_${job.job_id}`)
            // We found a match for the current job id and the active job id
            if (activeJobs[AJIndex].job_id === `${serverIndex}_${job.job_id}`) {
                console.log(`Match found for ${job.job_id}`)
                activeJobs[AJIndex].active = true;
                return false;
            } else {
                console.log(`No match: ${activeJobs[AJIndex].job_id}!==${serverIndex}_${job.job_id}`)
            }
        });
    });
}

/**
 * Function that is run when data is received back from json api
 * @param data all data returned from the ajax request
 * @param serverIndex
 * @param serverUrl the url of the server the job is running on
 * @param serverCount
 * @returns {*}
 */
function refreshJobsSuccess(data, serverIndex, serverUrl, serverCount) {
    checkActiveJobs(data, serverIndex);
    $.each(data.results, function (_index, job) {
        console.log(job.job_id)
        job.job_id = `${serverIndex}_${job.job_id}`;
        job.ripper = (data.arm_name ? data.arm_name : "");
        job.server_url = serverUrl;
        job.active = true;
        if (activeJobs.some(e => e.job_id === job.job_id)) {
            var oldJob = activeJobs.find(e => e.job_id === job.job_id);
            activeJobs[activeJobs.indexOf(oldJob)] = job;
            updateJobItem(oldJob, job);
        } else {
            activeJobs.push(job);
            $("#joblist").append(addJobItem(job, data.authenticated));
        }
        serverCount--;
    });
    return serverCount;
}

function checkNotifications(data) {
    $.each(data.notes, function (notifyIndex, note) {
        if ($(`#toast${note.id}`).length) {
            // Exists.
            console.log("element exists, skipping add");
        }else {
            console.log(note);
            addToast(note.title, note.message, note.id);
        }
    });
}

/**
 * Function set as an interval to update all jobs from api
 */
function refreshJobs() {
    let serverCount = activeServers.length;
    $.each(activeServers, function (serverIndex, serverUrl) {
        $.ajax({
            url: serverUrl + "/json?mode=joblist",
            type: "get",
            timeout: 2000,
            error: function () {
                --serverCount;
            },
            success: function (data) {
                serverCount = refreshJobsSuccess(data, serverIndex, serverUrl, serverCount);
            },
            complete: function (data) {
                refreshJobsComplete();
                if(typeof data !== 'undefined' && data.responseJSON) {
                    checkNotifications(data.responseJSON);
                }
            }
        });
    });
}

/**
 * Function to push all child servers from arm.yaml config into links on the homepage
 */
function pushChildServers() {
    activeServers.push(location.origin);
    const childs = $("#children");
    const children = childs.text().trim();
    if (children) {
        const childLinks = [];
        const childrenArr = children.split(",");
        $.each(childrenArr, function (_index, value) {
            activeServers.push(value);
            childLinks.push(`<a target="_blank" rel="noopener" href="${escapeHtml(value)}">${escapeHtml(value)}</a>`);
        });
        childs.html(`<h3 class="section-title">Other rippers</h3>${childLinks.join("<br>")}`).prop("hidden", false);
    }
}
