/*jshint multistr: true */
/*jshint esversion: 6 */
/*global $:false, jQuery:false */
/* jshint node: true */
/* jshint strict: false */

let hrrref = "";
let activeJob = null;
let actionType = null;
let z = "";

/**
 * Check if users has the understands cookie - if not show the warning dialog
 * Runs on page loaded
 * @param {boolean} seen Should be checkCookie()
 */
function checkNewUser(seen) {
    if (seen === false) {
        /*have not agreed to understanding the risks, show modal*/
        hrrref = "entryWarn";
        $("div .modal-title").text("Edit the job database?");
        $("div.modal-body").html("<p>Actions on this page change ARM's job records straight away and cannot be undone. " +
            "A careless delete can remove your whole rip history.</p><p class=\"mb-0\">ARM remembers your answer on this browser.</p>");
        $("#save-yes").text("Continue").removeClass("btn-danger").addClass("btn-primary");
        $("#save-no").text("Go back");
        $(MODEL_ID).modal("show");
        $(DB_SUCCESS_BTN_ID ).addClass("d-none");
        $(DB_FAIL_BTN_ID).addClass("d-none");
        $("#message3").addClass("d-none");
        $("#message1").addClass("d-none");
    }
}


/**
 * read the understands cookie and check it's not "" or null
 * understands cookie should always be =yes
 * the value isn't important, just that they have the cookie
 * @returns {boolean}
 */
function checkCookie() {
    const understands = getCookie("understands");
    return understands !== "" && understands !== null;
}

/**
 * Get the understands cookie and return "yes" if we find it
 * @param cname {String} Cookie name
 * @returns {string|null}
 */
function getCookie(cname) {
    const name = cname + "=";
    const decodedCookie = decodeURIComponent(document.cookie);
    const ca = decodedCookie.split(";");
    // loop through each cookie and find our cookie. Not really needed, as we only use 1 cookie
    for (const raw of ca) {
        // document.cookie separates cookies with "; ", so every cookie after the first starts with a space
        const c = raw.trim();
        if (c.startsWith(name)) {
            // Returns "yes" if we find our cookie
            return c.substring(name.length);
        }
    }
    return null
}

/**
 * Set our cookie
 * @param cname {String} Cookie name
 * @param cvalue {String} Cookie value
 * @param exdays {BigInt} Expiry days the cookie should last
 */
function setCookie(cname, cvalue, exdays) {
    const d = new Date();
    d.setTime(d.getTime() + (exdays * 24 * 60 * 60 * 1000));
    const expires = `expires=${d.toUTCString()}`;
    document.cookie = `${cname}=${cvalue};${expires};path=/;SameSite=Lax`;
}

function switchDelete() {
    $("#jobId" + activeJob).remove();
    $(MSG_1_ID).text("Job deleted");
    hideModal();
    setTimeout(
        function () {
            $("#message1").addClass("d-none");
        },
        5000
    );
}

function switchAbandon() {
    $("#status" + activeJob).attr("data-status", "fail").attr("title", "fail").text("Failed");
    $("#jobId" + activeJob).attr("data-status", "fail");
    $(MSG_1_ID).text("Job abandoned");
    hideModal();
    setTimeout(
        function () {
            $("#message1").addClass("d-none");
        },
        5000
    );
}

function switchLogFile(data) {
    $(this).find(MODAL_TITLE).text("Logfile");
    $(MSG_1_ID).text("Showing the log below");
    $(CARD_DECK).html(`<section style="grid-column: 1 / -1;"><h2 class="section-title">${escapeHtml(data.job_title)}</h2>
                       <pre class="log-view">${escapeHtml(data.log)}</pre></section>`);
    window.scrollTo({top: 0, behavior: "smooth"});
    hideModal();
}

function switchSearch(data) {
    $(this).find(MODAL_TITLE).text("searching....");
    $(CARD_DECK).html("");
    const size = Object.keys(data.results).length;
    console.log("length = " + size);
    if (size > 0) {
        $.each(data.results, function (_index, value) {
            z = addJobItem(value, true, {actions: "database"});
            $(CARD_DECK).append(z);
        });
        console.log(data);
        $(MSG_1_ID).text(`Found ${size} matching job${size === 1 ? "" : "s"}`);
        $("#m-body").addClass("bd-example-modal-lg");
        $("#m-body").modal("handleUpdate");
        $(MODEL_ID).modal("toggle");
        $("#message1").removeClass("d-none").removeClass("alert-danger").addClass(SUCCESS_CLASS);
        $("#message2").addClass("d-none");
        $("#message3").addClass("d-none");
    } else {
        $(MSG_1_ID).text("No jobs match that title");
        $("#message1").removeClass("d-none").removeClass(SUCCESS_CLASS).addClass("alert-danger");
        $(MODEL_ID).modal("toggle");
    }
}

function switchFixPerms() {
    $("#jobId" + activeJob).addClass("job-ok");
    $(MSG_1_ID).text("Permissions fixed");
    hideModal();
    setTimeout(
        function () {
            $("#message1").addClass("d-none");
            },
        5000
    );
}

/**
 * In the event of a failed request warn the user and then hide the
 * messages after a timeout
 */
function processFailedReturn(data) {
    $("#errorMessage").remove();
    $("#message3 > div").append(`<p id="errorMessage" class="mb-0">${escapeHtml(data.Error)}</p>`);
    $("#message3").removeClass("d-none");
    $("#message1").addClass("d-none");
    $("#message2").addClass("d-none");
    $(MODEL_ID).modal("toggle");
    setTimeout(
        function () {
            $("#message3").addClass("d-none");
        },
        5000
    );
}

/**
 * Case switch for return results from arm api
 * @param data returned data from ajax request
 */
function proccessReturn(data) {
    if (data.success) {
        switch (data.mode) {
            case "delete":
                switchDelete();
                break;
            case "abandon":
                switchAbandon();
                break;
            case "logfile":
                switchLogFile.call(this, data);
                break;
            case "search":
                switchSearch.call(this, data);
                break;
            case "fixperms":
                switchFixPerms();
                break;
            default:
                $(MODEL_ID).modal("toggle");
                break;
        }
    } else {
        processFailedReturn(data);
    }
}

/**
 * Used by the yes button trigger
 * Shown on the search modal and the Warning modal
 */
function checkHref() {
    if (hrrref !== "") {
        // Add the spinner to let them know we are loading
        $("#m-body").append("<div class=\"d-flex justify-content-center\">" +
            "<div class=\"spinner-border\" role=\"status\"><span class=\"sr-only\">Loading...</span></div></div>");
        if (actionType === "search") {
            console.log("searching");
            console.log("q=" + $(SEARCH_BOX_ID).val());
            hrrref = hrrref + $(SEARCH_BOX_ID).val();
            console.log("href=" + hrrref);
        }
        if (hrrref === "entryWarn") {
            setCookie("understands", "yes", 66);
            $(MODEL_ID).modal("toggle");
            $(DB_SUCCESS_BTN_ID).removeClass("d-none");
            $(DB_FAIL_BTN_ID).removeClass("d-none");
            hrrref = "";
        }
        $.get(hrrref, function (data) {
            console.log(data.success);
            console.log("#jobId" + activeJob);
            proccessReturn(data);
        }, "json");
    }
}

/**
 * Function to get jobs (success/fail buttons) from the arm api
 * @param getJobsHREF link to the json api
 */
function fetchJobs(getJobsHREF) {
    // Add the spinner to let them know we are loading
    $(MODEL_ID).modal("show");
    $(MODAL_TITLE).text("Loading...");
    $(".modal-body").html("<div class=\"d-flex justify-content-center\"><div class=\"spinner-border\" role=\"status\"><span class=\"sr-only\">Loading...</span></div></div>");
    $.get(getJobsHREF, function (data) {
        if (data.success === true) {
            $(CARD_DECK).html("");
            const size = Object.keys(data.results).length;
            if (size > 0) {
                $(MSG_1_ID).text(`Showing ${size} job${size === 1 ? "" : "s"}`);
                $.each(data.results, function (_index, value) {
                    $(CARD_DECK).append(addJobItem(value, true, {actions: "database"}));
                });
                $(".pager").addClass("d-none");
            } else {
                $(MSG_1_ID).text("No jobs with that status");
            }
            setTimeout(
                function () {
                    $("#message1").addClass("d-none");
                    },
                5000
            );
        }
        timeOutModal()
    }, "json");
    $(MODAL_FOOTER).removeClass("d-none");
}

/**
 * Used to add "Return" key press on the search box
 */
function triggerSearchKeyPress() {
    $(SEARCH_BOX_ID).on("keydown", function (event) {
        if (event.which === 13) {
            $("#save-yes").click();
        }
    });
}

/**
 * hideModal sometimes needs to be delayed, if triggered too soon it won't hide the modal
 */
function timeOutModal(){
    setTimeout(
        function () {
            hideModal();
            },
        2000
    );
}
$(document).ready(function () {
    //Check if user is new
    checkNewUser(checkCookie());
    // Add the btn click event for success button
    $(DB_SUCCESS_BTN_ID).bind("click", function () {
        hrrref = "/json?mode=getsuccessful";
        $(MODAL_FOOTER).addClass("d-none");
        fetchJobs(hrrref);
    });
    // Add the btn click event for fail button
    $(DB_FAIL_BTN_ID).bind("click", function () {
        hrrref = "/json?mode=getfailed";
        $(MODAL_FOOTER).addClass("d-none");
        fetchJobs(hrrref);
    });
    // Set the event for return key press on the search input
    triggerSearchKeyPress();
    $("#save-yes").bind("click", function () {
        console.log(hrrref);
        // Check we have the search query & it must be more than 3 chars
        if ($("input#searchquery").length) {
            const searchQuery = $("input#searchquery").val().length;
            if (searchQuery < 3) {
                $(SEARCH_BOX_ID).addClass("is-invalid");
                return false;
            }
        }
        checkHref();
        return true;
    });
    $("#save-no").bind("click", function () {
        if (hrrref === "entryWarn") {
            console.log("use wants to go away");
            window.location.href = "/";
            return false;
        } else {
            console.log("user shouldn't be here...");
            $(MODEL_ID).modal("toggle");
        }
        return true;
    });
    // When user clicks a job button store the data in the dom for later use if they confirm in the modal
    $(MODEL_ID).on("show.bs.modal", function (event) {
        const button = $(event.relatedTarget); // Button that triggered the modal
        actionType = button.data("type"); // Extract info from data-* attributes
        hrrref = button.data("href");
        activeJob = button.data("jobid");
        const modal = $(this);
        updateModal(modal);
        triggerSearchKeyPress();
    });
});
