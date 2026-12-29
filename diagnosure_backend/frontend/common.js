// Shared helpers for DiagnoSure pages: login token handling and the risk panel.

function getUserData() {
    try {
        return JSON.parse(localStorage.getItem("userData") || "{}");
    } catch (e) {
        return {};
    }
}

// Escape text before putting it inside innerHTML (e.g. a typed patient name).
function escapeHtml(text) {
    return String(text == null ? "" : text)
        .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
}

function logoutAndRedirect() {
    localStorage.removeItem("userLoggedIn");
    localStorage.removeItem("userData");
    window.location.href = "login.html";
}

// fetch() that sends the login token. If the server says the token is missing
// or expired (401), the user is sent back to the login page.
async function authFetch(url, options = {}) {
    const token = getUserData().token;
    const headers = Object.assign({ "Content-Type": "application/json" }, options.headers || {});
    if (token) headers["Authorization"] = "Bearer " + token;
    const response = await fetch(url, Object.assign({}, options, { headers }));
    if (response.status === 401 && token) {
        alert("Your session has expired. Please log in again.");
        logoutAndRedirect();
        throw new Error("Session expired");
    }
    return response;
}

// Shows the risk level, warning signs, matched symptoms and specialist for the
// top result, right under the list of possible conditions.
function showRiskPanel(result) {
    const list = document.getElementById("resultTopMatches");
    if (!list || !result) return;

    let panel = document.getElementById("resultRisk");
    if (!panel) {
        panel = document.createElement("div");
        panel.id = "resultRisk";
        panel.style.cssText = "margin-top:16px;padding:14px 16px;border-radius:10px;font-size:14px;line-height:1.5;";
        list.insertAdjacentElement("afterend", panel);
    }
    panel.innerHTML = "";

    const colours = {
        High: ["#fdecea", "#c62828"],
        Moderate: ["#fff4e5", "#b26a00"],
        Low: ["#e8f5e9", "#2e7d32"],
    };
    const risk = result.risk || "Low";
    const [bg, fg] = colours[risk] || colours.Low;
    panel.style.background = bg;
    panel.style.border = "1px solid " + fg;

    const head = document.createElement("div");
    head.style.cssText = "font-weight:700;color:" + fg + ";";
    head.textContent = "Risk level: " + risk;
    panel.appendChild(head);

    const addLine = (label, text, colour) => {
        const line = document.createElement("div");
        if (colour) line.style.color = colour;
        const b = document.createElement("b");
        b.textContent = label + " ";
        line.appendChild(b);
        line.appendChild(document.createTextNode(text));
        panel.appendChild(line);
    };

    const flags = result.red_flags_detected || [];
    if (flags.length > 0) {
        addLine("Warning signs:", flags.join(", ") + ". Please seek medical care promptly.", fg);
    }
    const matched = result.matched_symptoms || [];
    if (matched.length > 0) {
        addLine("Matched symptoms:", matched.join(", "));
    }
    if (result.specialist) {
        addLine("Suggested specialist:", result.specialist);
    }
    if (result.notes) {
        addLine("Note:", result.notes);
    }
}
