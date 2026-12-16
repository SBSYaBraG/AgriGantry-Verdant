// The Pi broadcasts status every half second. Answer on receipt so an inactive
// tab does not depend on browser timers. Only the owner's reply counts at the Pi.
function bindGardenRouteHeartbeat(socket) {
  socket.on("status_update", ({panel}) => {
    if (socket.connected && panel && panel.active !== "jog" && (panel.active || panel.demo)) {
      socket.volatile.emit("panel_garden", {action: "watch"});
    }
  });
}

/* Each press has a token. A delayed network reply can only affect that press. */
function bindHeldJog(buttons, socket, canDrive, feedback) {
  let held = null;

  function sendRelease(press) {
    if (press.token && socket.connected && socket.id === press.sid) {
      socket.emit("panel_garden", {action: "jog_release", press: press.token});
    }
  }
  function release() {
    if (!held) return;
    const press = held;
    held = null;
    press.button.setAttribute("aria-pressed", "false");
    sendRelease(press);
  }
  function renew() {
    if (!held) return;
    if (!canDrive() || held.sid !== socket.id) return release();
    if (held.token) socket.volatile.emit("panel_garden", {action: "jog_keep", press: held.token});
  }
  function start(button, input) {
    if (held || button.disabled || !canDrive()) return false;
    const press = {button, input, sid: socket.id, token: null};
    held = press;
    button.setAttribute("aria-pressed", "true");
    socket.timeout(1500).emit("panel_garden", {
      action: "jog_start", axis: button.dataset.axis, sign: Number(button.dataset.sign)
    }, (timeout, reply) => {
      if (timeout || !reply?.ok || !reply.press) {
        if (held === press) {
          release();
          feedback(reply?.error || "Jog acknowledgement timed out. Release and press the arrow again.");
        }
        return;
      }
      press.token = reply.press;
      if (held === press) renew();
      else sendRelease(press);
    });
    return true;
  }
  for (const button of buttons) {
    button.setAttribute("aria-pressed", "false");
    button.addEventListener("pointerdown", event => {
      if (event.button !== 0 || !event.isPrimary) return;
      event.preventDefault();
      // Without pointer capture an up outside the pad can go unobserved.
      try { button.setPointerCapture(event.pointerId); } catch { return; }
      start(button, event.pointerId);
    });
    for (const type of ["pointerup", "pointercancel", "lostpointercapture"]) {
      button.addEventListener(type, event => {
        if (held?.button === button && held.input === event.pointerId) release();
      });
    }
    button.addEventListener("keydown", event => {
      if (event.key !== " " && event.key !== "Enter") return;
      event.preventDefault();
      if (!event.repeat) start(button, event.key);
    });
    button.addEventListener("keyup", event => {
      if (held?.button === button && held.input === event.key) {
        event.preventDefault();
        release();
      }
    });
    button.addEventListener("blur", () => { if (held?.button === button) release(); });
    button.addEventListener("contextmenu", event => event.preventDefault());
  }
  setInterval(renew, 90);
  window.addEventListener("blur", release);
  window.addEventListener("pagehide", release);
  window.addEventListener("farmbot:page", event => { if (event.detail !== "controls") release(); });
  document.addEventListener("visibilitychange", () => { if (document.hidden) release(); });
  socket.on("disconnect", release);
  return {isHeld: button => held?.button === button};
}
