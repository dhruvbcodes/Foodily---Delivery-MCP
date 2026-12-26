// Genie's page. Server text is only ever set as text, never as HTML: restaurant data is untrusted.

const $ = (selector, root = document) => root.querySelector(selector);

function el(tag, props = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children);
  return node;
}

async function api(method, path, body) {
  const response = await fetch("/api" + path, {
    method,
    headers: body && { "Content-Type": "application/json" },
    body: body && JSON.stringify(body),
  });
  if (response.status === 204) return null;
  const data = await response.json();
  if (response.ok) return data;
  if (response.status === 401 && path !== "/auth/login") showAuth();
  const { message, details } = data.error;
  throw new Error(Array.isArray(details) ? details[0].msg : message);
}

// ---------------------------------------------------------------- log in and profile

for (const slot of document.querySelectorAll(".profile-fields")) {
  slot.append($("#profile-fields").content.cloneNode(true));
}

function formData(form) {
  const data = Object.fromEntries(new FormData(form));
  if (form.elements.diet) {
    data.allergens = new FormData(form).getAll("allergens");
    data.default_budget = Number(data.default_budget);
  }
  return data;
}

function onSubmit(form, action) {
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const error = $(".error", form);
    const button = $(".primary", form);
    error.textContent = "";
    button.disabled = true;
    try {
      await action(formData(form));
    } catch (e) {
      error.textContent = e.message;
    }
    button.disabled = false;
  });
}

function showAuth() {
  $("#auth").hidden = false;
  $("#app").hidden = $("#top").hidden = true;
}

for (const path of ["login", "signup"]) {
  onSubmit($("#" + path), async (data) => {
    await api("POST", "/auth/" + path, data);
    await start();
  });
}
for (const button of document.querySelectorAll("[data-show]")) {
  button.onclick = () => {
    $("#login").hidden = button.dataset.show !== "login";
    $("#signup").hidden = button.dataset.show !== "signup";
  };
}

const profile = $("#profile");
$("#edit-profile").onclick = async () => {
  const me = await api("GET", "/me");
  const form = $("form", profile);
  for (const name of ["city", "address_line", "diet", "default_budget"]) form.elements[name].value = me[name];
  for (const box of form.elements.allergens) box.checked = me.allergens.includes(box.value);
  profile.showModal();
};
$("[data-close]").onclick = () => profile.close();
onSubmit($("form", profile), async (data) => {
  await api("PATCH", "/me", data);
  profile.close();
  drawCart(await api("GET", "/cart"));
});

$("#logout").onclick = async () => {
  await api("POST", "/auth/logout");
  location.reload();
};

// ---------------------------------------------------------------- cart

const rupees = (n) => "₹" + n.toLocaleString("en-IN");
const mark = (type) => el("span", { className: "mark " + type, role: "img", ariaLabel: type === "nonveg" ? "Non-veg" : type === "egg" ? "Contains egg" : "Veg" });
const total = (amount) => el("div", { className: "total" }, el("span", {}, "Total"), el("span", {}, rupees(amount)));

function drawCart(cart) {
  const panel = $("#cart");
  $("#cart-toggle").textContent = cart.item_count ? `Cart (${cart.item_count})` : "Cart";
  if (!cart.items.length) {
    panel.replaceChildren(el("h2", {}, "Your cart"), el("p", { className: "muted" }, "Empty for now. Ask Genie for a dish and it shows up here."));
    return;
  }
  const lines = cart.items.map((item) => {
    const step = (by, label) =>
      el("button", { ariaLabel: `${label} ${item.name}`, onclick: () => setQuantity(item, item.quantity + by) }, by > 0 ? "+" : "−");
    return el("li", {}, mark(item.veg_type), el("span", {}, item.name), el("span", {}, rupees(item.line_total)),
      el("div", { className: "qty" }, step(-1, "One less"), el("span", {}, String(item.quantity)), step(1, "One more")));
  });
  panel.replaceChildren(
    el("h2", {}, "Your cart"),
    el("p", { className: "muted" }, `${cart.restaurant_name}, about ${cart.eta_minutes} min`),
    el("ul", { className: "lines" }, ...lines),
    total(cart.total),
    cart.over_budget ? el("p", { className: "error" }, `Above your usual ${rupees(cart.budget)}`) : "",
    el("button", { className: "primary", disabled: busy, onclick: () => send("Check out") }, "Review order"),
  );
}

async function setQuantity(item, quantity) {
  retirePreviews();
  try {
    drawCart(await api("PATCH", "/cart/items/" + item.dish_id, { quantity }));
  } catch (e) {
    add(el("p", { className: "genie error" }, e.message));
  }
}

$("#cart-toggle").onclick = () => {
  const open = $("#cart").classList.toggle("open");
  $("#cart-toggle").ariaExpanded = open;
};

// ---------------------------------------------------------------- chat

const log = $("#log");
let busy = false;

function add(node) {
  log.append(node);
  log.scrollTop = log.scrollHeight;
  return node;
}

function setBusy(value) {
  busy = value;
  for (const button of document.querySelectorAll("#composer button, #cart button, #new-chat")) button.disabled = value;
}

// Only the newest preview can be confirmed.
const retirePreviews = () => log.querySelectorAll(".card > button").forEach((button) => button.remove());

const TOOL_LABELS = {
  search_restaurants: "Searched restaurants",
  get_menu: "Read a menu",
  add_to_cart: "Added to cart",
  update_cart_item: "Changed the cart",
  view_cart: "Checked the cart",
  preview_order: "Priced the order",
  place_order: "Placed the order",
  track_order: "Tracked the order",
  cancel_order: "Cancelled the order",
};

function toolLine({ name, args, ok, summary }) {
  const label = ok ? TOOL_LABELS[name] ?? name : `${name} was refused`;
  const rows = Object.entries({ tool: name, ...args }).flatMap(([key, value]) => [
    el("dt", {}, key.replaceAll("_", " ")),
    el("dd", {}, String(value)),
  ]);
  return el("details", { className: ok ? "tool" : "tool refused" }, el("summary", {}, `${label}: ${summary}`), el("dl", {}, ...rows));
}

function previewCard(preview) {
  const lines = preview.items.map((item) =>
    el("li", {}, mark(item.veg_type), el("span", {}, `${item.quantity} × ${item.name}`), el("span", {}, rupees(item.line_total))));
  return el("div", { className: "card" },
    el("h2", {}, preview.restaurant_name),
    el("ul", { className: "lines" }, ...lines),
    total(preview.total),
    el("p", { className: "muted" }, `To ${preview.delivery_address}, in about ${preview.eta_minutes} min`),
    el("button", { className: "primary", onclick: () => send("Yes") }, "Place order"));
}

const STAGES = { PLACED: "Placed", ACCEPTED: "Accepted", PREPARING: "Being prepared", OUT_FOR_DELIVERY: "Out for delivery", DELIVERED: "Delivered" };

function orderCard(order) {
  const card = el("div", { className: "card" });
  const draw = ({ status, restaurant_name, total }) => {
    const names = Object.keys(STAGES);
    const reached = names.indexOf(status);
    card.replaceChildren(el("h2", {}, `${restaurant_name}, ${rupees(total)}`),
      status === "CANCELLED"
        ? el("p", { className: "error" }, "Cancelled")
        : el("ol", { className: "stages" }, ...names.map((name, i) =>
            el("li", { className: (i <= reached ? "done" : "") + (i === reached ? " now" : "") }, STAGES[name]))));
    if (["DELIVERED", "CANCELLED"].includes(status)) updates.close();
  };
  const updates = new EventSource(`/api/orders/${order.order_id}/events`);
  updates.onmessage = (event) => draw(JSON.parse(event.data));
  draw(order);
  return card;
}

async function* serverEvents(response) {
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  for (;;) {
    const { done, value } = await reader.read();
    if (done) return;
    buffer += value;
    const blocks = buffer.split("\n\n");
    buffer = blocks.pop();
    for (const block of blocks) {
      const field = (name) => block.split("\n").find((line) => line.startsWith(name + ": "))?.slice(name.length + 2);
      if (field("event")) yield [field("event"), JSON.parse(field("data"))];
    }
  }
}

async function send(message, { aloud = false } = {}) {
  if (busy) return;
  setBusy(true);
  $(".empty")?.remove();
  retirePreviews();
  $("#cart").classList.remove("open");
  add(el("p", { className: "me" }, message));
  let reply = "";
  let bubble = add(el("p", { className: "genie busy" }));

  const place = (node) => {
    if (!bubble.textContent) bubble.remove();
    add(node);
    bubble = add(el("p", { className: "genie busy" }));
  };
  const handlers = {
    text({ text }) {
      reply += text;
      bubble.classList.remove("busy");
      bubble.textContent = (bubble.textContent + text).replaceAll("**", "").trimStart();
      log.scrollTop = log.scrollHeight;
    },
    tool: (data) => place(toolLine(data)),
    cart: drawCart,
    preview: (data) => place(previewCard(data)),
    order: (data) => place(orderCard(data)),
    error: (data) => place(el("p", { className: "genie error" }, data.message)),
    done() {},
  };
  try {
    const response = await fetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ message }),
    });
    if (response.status === 401) return showAuth();
    if (!response.ok) throw new Error("Genie could not read that message.");
    for await (const [event, data] of serverEvents(response)) handlers[event](data);
  } catch (e) {
    handlers.error({ message: e.name === "TypeError" ? "The connection dropped. Check your internet and send it again." : e.message });
  } finally {
    if (aloud) say(reply.replaceAll("**", ""));
    if (!bubble.textContent) bubble.remove();
    setBusy(false);
    if (!$("#app").hidden) drawCart(await api("GET", "/cart"));
    $("#message").focus();
  }
}

$("#composer").onsubmit = (event) => {
  event.preventDefault();
  const input = $("#message");
  const message = input.value.trim();
  if (!message || busy) return;
  input.value = "";
  send(message);
};

// ---------------------------------------------------------------- voice

// Replies are read out only when the user spoke. An empty text just unlocks speech on iOS.
function say(text) {
  speechSynthesis.cancel();
  speechSynthesis.speak(Object.assign(new SpeechSynthesisUtterance(text), { lang: "en-IN" }));
}

const mic = $("#mic");
mic.hidden = !window.MediaRecorder || !navigator.mediaDevices;
let recorder;

mic.onclick = async () => {
  if (recorder?.state === "recording") return recorder.stop();
  say("");
  try {
    const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    const chunks = [];
    recorder = new MediaRecorder(stream, { audioBitsPerSecond: 32000 });
    recorder.ondataavailable = (event) => chunks.push(event.data);
    recorder.onstop = async () => {
      clearTimeout(timer);
      stream.getTracks().forEach((track) => track.stop());
      mic.classList.remove("on");
      mic.textContent = "Speak";
      await sendSpeech(new Blob(chunks, { type: recorder.mimeType }));
    };
    recorder.start();
    mic.classList.add("on");
    mic.textContent = "Stop";
    const timer = setTimeout(() => recorder.stop(), 30_000);
  } catch {
    add(el("p", { className: "genie error" }, "Genie can't use the microphone. Allow it in your browser settings, or type instead."));
  }
};

async function sendSpeech(audio) {
  setBusy(true);
  let text;
  try {
    const response = await fetch("/api/voice", { method: "POST", headers: { "Content-Type": audio.type }, body: audio });
    const data = await response.json();
    text = response.ok ? data.text || "" : null;
    if (!text) add(el("p", { className: "genie error" }, data.error?.message ?? "I didn't hear anything. Try again, a little closer to the mic."));
  } catch {
    add(el("p", { className: "genie error" }, "The connection dropped. Check your internet and try again."));
  }
  setBusy(false);
  if (text) await send(text, { aloud: true });
}

function drawEmpty({ usual, moment, ideas }) {
  if (usual) ideas.unshift(`My usual from ${usual}`);
  add(el("div", { className: "empty" },
    el("h1", {}, "What do you feel like eating?"),
    el("p", { className: "muted" }, moment),
    el("div", { className: "chips" }, ...ideas.map((idea) => el("button", { onclick: () => send(idea) }, idea)))));
}

$("#new-chat").onclick = async () => {
  await api("DELETE", "/chat");
  await start();
};

// ---------------------------------------------------------------- start

async function start() {
  const chat = await api("GET", "/chat");
  drawCart(await api("GET", "/cart"));
  $("#auth").hidden = true;
  $("#app").hidden = $("#top").hidden = false;
  log.replaceChildren();
  for (const { role, content } of chat.messages) add(el("p", { className: role === "user" ? "me" : "genie" }, content.trim()));
  if (!chat.messages.length) drawEmpty(chat);
  $("#message").focus();
}

start().catch(showAuth);
