// Captive portal — WiFi setup

function signalIcon(rssi) {
  const bars = rssi >= -50 ? 4 : rssi >= -60 ? 3 : rssi >= -70 ? 2 : 1;
  let html = '<span class="signal">';
  for (let i = 1; i <= 4; i++) {
    html += '<span class="bar bar' + i + (i <= bars ? ' on' : '') + '"></span>';
  }
  return html + '</span>';
}

function scanNetworks() {
  const nets = document.getElementById("networks");
  const scanBar = document.getElementById("scan-bar");
  scanBar.innerHTML = '<span class="scan-status">Scanning\u2026</span>';
  nets.innerHTML = "";

  const xhr = new XMLHttpRequest();
  xhr.timeout = 15000;
  xhr.onload = function() {
    try {
      renderNetworks(JSON.parse(xhr.responseText));
    } catch {
      scanDone("Scan failed");
    }
  };
  xhr.onerror = xhr.ontimeout = function() {
    scanDone("Scan failed");
  };
  xhr.open("GET", "/scan");
  xhr.send();
}

function renderNetworks(data) {
  // The server the display uses now (config.json, which /scan answers too).
  const serverInput = document.getElementById("server");
  if (data.server && serverInput && !serverInput.value) serverInput.value = data.server;
  const nets = document.getElementById("networks");
  nets.innerHTML = "";

  const seen = {};
  const aps = [];
  if (data.aps) {
    for (let i = 0; i < data.aps.length; i++) {
      const ap = data.aps[i];
      if (ap.ssid && !seen[ap.ssid]) {
        seen[ap.ssid] = true;
        aps.push(ap);
      }
    }
  }
  aps.sort(function(a, b) { return b.rssi - a.rssi; });

  if (aps.length === 0) {
    scanDone("No networks found");
    return;
  }

  const ssidInput = document.getElementById("ssid");
  for (let j = 0; j < aps.length; j++) {
    (function(ap) {
      const div = document.createElement("div");
      div.className = "net";
      // The name is anyone's to broadcast: drawn as text, never as markup.
      const name = document.createElement("span");
      name.className = "net-name";
      name.textContent = ap.ssid;
      div.appendChild(name);
      div.insertAdjacentHTML("beforeend",
        '<span class="net-info">' +
        signalIcon(ap.rssi) +
        (ap.lock ? '<svg class="net-lock" width="12" height="12" viewBox="0 0 24 24" fill="currentColor"><path d="M18 10h-1V7A5 5 0 007 7v3H6a2 2 0 00-2 2v8a2 2 0 002 2h12a2 2 0 002-2v-8a2 2 0 00-2-2zM9 7a3 3 0 016 0v3H9V7z"/></svg>' : '') +
        '</span>');
      div.addEventListener("click", function() {
        const all = nets.querySelectorAll(".net");
        for (let k = 0; k < all.length; k++) all[k].classList.remove("selected");
        div.classList.add("selected");
        ssidInput.value = ap.ssid;
        document.getElementById("psk").focus();
      });
      nets.appendChild(div);
    })(aps[j]);
  }

  scanDone();
}

function scanDone(msg) {
  const scanBar = document.getElementById("scan-bar");
  const text = msg ? msg + ' \u2014 ' : '';
  scanBar.innerHTML = '<a href="#" id="scan-btn">' + text + 'Scan for networks</a>';
  document.getElementById("scan-btn").addEventListener("click", function(e) {
    e.preventDefault();
    scanNetworks();
  });
}

function init() {
  // Scan button
  document.getElementById("scan-btn").addEventListener("click", function(e) {
    e.preventDefault();
    scanNetworks();
  });

  // Password show/hide toggle
  const pskInput = document.getElementById("psk");
  const eyeShow = document.getElementById("eye-show");
  const eyeHide = document.getElementById("eye-hide");
  document.getElementById("toggle-psk").addEventListener("click", function() {
    const showing = pskInput.type === "text";
    pskInput.type = showing ? "password" : "text";
    eyeShow.style.display = showing ? "" : "none";
    eyeHide.style.display = showing ? "none" : "";
  });

  // Form submission
  const form = document.getElementById("wifi-form");
  const btn = document.getElementById("btn-connect");
  const errorEl = document.getElementById("connect-error");
  form.addEventListener("submit", function(e) {
    e.preventDefault();
    const ssid = document.getElementById("ssid").value.trim();
    const psk = pskInput.value;
    const server = document.getElementById("server").value.trim();
    if (!ssid) return;

    btn.disabled = true;
    btn.textContent = "Connecting\u2026";
    if (errorEl) errorEl.style.display = "none";

    const xhr = new XMLHttpRequest();
    // Server's connection-test loop is 25s; pad to 30s here so a slow
    // DHCP doesn't time out the XHR while the server is still working.
    // The server sends its JSON response BEFORE deferring the reboot, so
    // we always get a real {"success":true|false} on either outcome —
    // which means we should NOT assume success on timeout/error.
    xhr.timeout = 30000;
    const showError = function(msg) {
      btn.disabled = false;
      btn.textContent = "Connect";
      if (errorEl) {
        errorEl.textContent = msg;
        errorEl.style.display = "";
      }
    };
    xhr.onload = function() {
      try {
        const resp = JSON.parse(xhr.responseText);
        if (resp.success) {
          // Connection verified — device is rebooting
          form.style.display = "none";
          document.getElementById("networks").style.display = "none";
          document.getElementById("scan-bar").style.display = "none";
          document.getElementById("success-msg").style.display = "";
        } else {
          // Connection test failed — show error, let user retry
          showError(resp.error || "Could not connect. Check the password and try again.");
        }
      } catch {
        // Server returned non-JSON. This is genuinely unexpected (server
        // always returns JSON). Surface as a failure so the user can retry,
        // not silently claim success.
        showError("Unexpected server response. Try again.");
      }
    };
    xhr.onerror = function() {
      showError("Could not reach the display. Make sure you're still on its luxtokens-XXXX network and try again.");
    };
    xhr.ontimeout = function() {
      showError("Connection test timed out. Check the password and try again.");
    };
    xhr.open("GET", "/wifisave?ssid=" + encodeURIComponent(ssid) + "&psk=" + encodeURIComponent(psk) +
             "&server=" + encodeURIComponent(server));
    xhr.send();
  });

  // If redirected with ?save
  if (location.search.indexOf("save") !== -1) {
    form.style.display = "none";
    document.getElementById("networks").style.display = "none";
    document.getElementById("scan-bar").style.display = "none";
    document.getElementById("success-msg").style.display = "";
    return;
  }

  // Auto-scan on load
  scanNetworks();
}

init();
