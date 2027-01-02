// The Discord command listener (Cloudflare Worker "fr24-autospotter").
// It answers Discord right away, then wakes up GitHub, which does the real work and posts the result.
// Needs two secrets:
// GITHUB_TOKEN: a fine-grained token for this repository with "Actions: read and write".
// OWNER_ID: the Discord user ID of the only person who may use the bot. Without it nobody can.

const PUBLIC_KEY = "84b7ff746b10c12d0cab1483f937825c317e67b2fd3f99eb2ec183c53be9268a"; // the bot's, not a secret
const REPO = "Dhdhmdhdhddh/FR24-autospotter-project-1.1-";
// Discord command -> what to run, and which branch's code to run it with
const COMMANDS = new Map([
  ["idcheck", { run: "idcheck", branch: "main" }],
  ["cardmake", { run: "cardmake", branch: "main" }],
  ["findflight", { run: "findflight", branch: "main" }],
  ["flightvideo", { run: "flightvideo", branch: "main" }],
  ["testidcheck", { run: "idcheck", branch: "test" }],
  ["customcardmake", { run: "customcard", branch: "main" }],
  ["testcardmake", { run: "cardmake", branch: "test" }],
  ["testcustomcardmake", { run: "customcard", branch: "test" }],
  ["testfindflight", { run: "findflight", branch: "test" }],
  ["testflightvideo", { run: "flightvideo", branch: "test" }],
]);

const hexToBytes = (hex) => Uint8Array.from(hex.match(/../g) ?? [], (b) => parseInt(b, 16));
const answer = (data) => Response.json(data);
const whisper = (content) => answer({ type: 4, data: { content, flags: 64 } }); // only the person who typed it sees it

async function isFromDiscord(request, body, publicKey) {
  const signature = request.headers.get("x-signature-ed25519") ?? "";
  const timestamp = request.headers.get("x-signature-timestamp") ?? "";
  if (!/^[0-9a-f]{128}$/i.test(signature) || !timestamp) return false;
  const key = await crypto.subtle.importKey("raw", hexToBytes(publicKey), { name: "Ed25519" }, false, ["verify"]);
  return crypto.subtle.verify("Ed25519", key, hexToBytes(signature), new TextEncoder().encode(timestamp + body));
}

// Button name from discord_utils.py -> what to run. The time gets a ~: take the closest moment there is.
function readButton(name) {
  const match = /^card:(main|test):(private|public):([0-9a-f]{6,9}):(\d{9,11})$/.exec(name ?? "");
  if (!match) return null;
  const [, branch, who, id, seconds] = match;
  const time = "~" + new Date(seconds * 1000).toISOString().slice(0, 16).replace("T", " ");
  return { job: { run: "cardmake", branch }, options: { id, time }, flags: who === "private" ? 64 : 0 };
}

const clock = (seconds) => new Date(seconds * 1000).toISOString().slice(11, 16);

// Button name from ask_button in discord_utils.py. The form keeps the same name, so it comes back with the answer.
function readAsk(name) {
  const match = /^ask:(main|test):([0-9a-f]{6,9}):(\d{1,10}):(\d{1,10}):(\d{1,10})$/.exec(name ?? "");
  if (!match) return null;
  const [guess, takeoff, landing] = match.slice(3).map(Number); // 0 means not known, no guess means still flying
  return { branch: match[1], id: match[2], guess, takeoff, landing };
}

// '999999998' or '50,000,000' -> that flight's ID, or null. IDs are flight numbers written with 0-9 and a-f.
function readNumber(text) {
  const digits = text.replace(/[#,.\s]/g, "");
  return /^\d{7,10}$/.test(digits) ? Number(digits).toString(16) : null;
}

// The form that asks which moment the card should show
function timeForm(name, { guess, takeoff, landing }) {
  const hint = takeoff && landing ? `It flew ${clock(takeoff)}–${clock(landing)} UTC.`
    : guess ? "In UTC, like 17:30."
    : `In UTC. It took off at ${clock(takeoff)}. Leave it empty for right now.`;
  const box = { type: 4, custom_id: "time", style: 1, max_length: 16, required: Boolean(guess), placeholder: "17:30" };
  if (guess) box.value = clock(guess);
  return answer({ type: 9, data: {
    custom_id: name, title: "Make a card",
    components: [
      { type: 18, label: "What time? (UTC)", description: hint, component: box },
      { type: 18, label: "Picture", component: { type: 3, custom_id: "view", options: [
        { label: "Whole screen", value: "screen", default: true },
        { label: "Just the card", value: "card" },
      ] } },
    ],
  } });
}

const isTime = (text) => /^(\d{4}-\d\d-\d\d[ T])?([01]?\d|2[0-3]):[0-5]\d$/.test(text);

const askGitHub = (path, env, body) => fetch(`https://api.github.com/repos/${REPO}/actions/${path}`, {
  method: "POST",
  headers: {
    Authorization: `Bearer ${env.GITHUB_TOKEN}`,
    Accept: "application/vnd.github+json",
    "User-Agent": "fr24-autospotter",
  },
  body: body && JSON.stringify(body),
});

// The Cancel button from working.py
async function cancel(run, env) {
  const response = await askGitHub(`runs/${run}/cancel`, env);
  if (response.ok) return answer({ type: 7, data: { content: "Cancelled.", components: [] } }); // changes the message itself
  if (response.status === 409) return whisper("Too late, it's already finished.");
  console.error("GitHub said", response.status, await response.text());
  return whisper(`I couldn't cancel it (code ${response.status}).`);
}

async function wakeGitHub(interaction, { run, branch }, options, env) {
  const response = await askGitHub("workflows/commands.yml/dispatches", env, {
    ref: branch,
    inputs: {
      command: run,
      flight_id: options.id ?? "",
      time: options.time ?? "",
      ...(options.view === "card" && { view: "card" }), // just the card, without the map
      ...(options.photo && { photo: options.photo, credit: options.copyright ?? "" }), // your own plane photo
      ...(options.boxes && { boxes: options.boxes }), // everything else for a custom card
      reply_to: `${interaction.application_id}/${interaction.token}`,
    },
  });
  if (response.ok) return;
  console.error("GitHub said", response.status, await response.text());
  await fetch(`https://discord.com/api/v10/webhooks/${interaction.application_id}/${interaction.token}/messages/@original`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ content: `I couldn't wake up GitHub (code ${response.status}).` }),
  });
}

// Every command with everything typed in it, kept forever in our own private database (the binding LOG).
// Cloudflare's log gets it too, but forgets it after a few days.
async function remember(env, command, boxes) {
  console.log("Command:", command, Object.entries(boxes).map(([name, value]) => `${name}:${value}`).join(" "));
  try {
    await env.LOG?.prepare("INSERT INTO commands (time, command, boxes) VALUES (?1, ?2, ?3)")
      .bind(new Date().toISOString(), command, JSON.stringify(boxes)).run();
  } catch (error) { // the command itself should still work
    console.error("Not saved:", String(error));
  }
}

export default {
  async fetch(request, env, ctx) {
    if (request.method !== "POST") return new Response(`FR24 autospotter is listening for ${COMMANDS.size} commands, card buttons, cancel buttons and forms.`);
    const body = await request.text();
    if (!(await isFromDiscord(request, body, env.DISCORD_PUBLIC_KEY ?? PUBLIC_KEY))) {
      return new Response("Not from Discord", { status: 401 });
    }
    const interaction = JSON.parse(body);
    if (interaction.type === 1) return answer({ type: 1 }); // Discord checking that we're here
    const person = (interaction.member?.user ?? interaction.user)?.id; // the ID, because a username can change hands
    if (!env.OWNER_ID || person !== env.OWNER_ID) return whisper("Sorry, only the owner of this bot can use it.");
    if (interaction.type === 3) {
      const running = /^cancel:(\d{6,15})$/.exec(interaction.data.custom_id ?? "");
      if (running) return cancel(running[1], env);
      const ask = readAsk(interaction.data.custom_id);
      if (ask) return timeForm(interaction.data.custom_id, ask);
      const button = readButton(interaction.data.custom_id);
      if (!button) return whisper("I don't know that button.");
      ctx.waitUntil(wakeGitHub(interaction, button.job, button.options, env));
      return answer({ type: 5, data: { flags: button.flags } }); // a new message, the alert stays as it is
    }
    if (interaction.type === 5) { // the form, filled in
      const ask = readAsk(interaction.data.custom_id);
      if (!ask) return whisper("I don't know that form.");
      const filled = (name) => (interaction.data.components ?? []).map((c) => c.component).find((c) => c?.custom_id === name);
      const typed = (filled("time")?.value ?? "").trim();
      ctx.waitUntil(remember(env, "time form", { id: ask.id, time: typed, view: filled("view")?.values?.[0] ?? "" }));
      if (typed ? !isTime(typed) : ask.guess) return whisper("Write the time like `17:30`. It's in UTC.");
      const time = typed || "~" + new Date().toISOString().slice(0, 16).replace("T", " ");
      ctx.waitUntil(wakeGitHub(interaction, { run: "cardmake", branch: ask.branch }, { id: ask.id, time, view: filled("view")?.values?.[0] }, env));
      return answer({ type: 5 });
    }
    if (interaction.type !== 2 || !COMMANDS.has(interaction.data.name)) return whisper("I don't know that command.");

    const options = Object.fromEntries((interaction.data.options ?? []).map((o) => [o.name, String(o.value).trim()]));
    const photo = interaction.data.resolved?.attachments?.[options.photo]?.filename; // the option itself is only a number
    ctx.waitUntil(remember(env, `/${interaction.data.name}`, { ...options, ...(photo && { photo }) }));
    const command = COMMANDS.get(interaction.data.name);
    if (command.run === "findflight") { // the date and time travel together, GitHub checks them
      if (options.time && !options.date) return whisper("Add the date too, like `08-25-2026`.");
      const when = [options.date, options.time].filter(Boolean).join(" ");
      ctx.waitUntil(wakeGitHub(interaction, command, { id: options.flight, time: when }, env));
      return answer({ type: 5 });
    }
    const custom = command.run === "customcard";
    if (options.number) {
      if (options.id) return whisper("Fill in `id` or `number`, not both.");
      options.id = readNumber(options.number);
      if (!options.id) return whisper("Write the number like `999999998`.");
      delete options.number;
    } else if (!options.id && !custom) return whisper("Fill in `id` or `number`, so I know which flight you mean.");
    if (/^(#.*|\d{9,})$/.test((options.id ?? "").replace(/[,\s]/g, ""))) { // real IDs aren't this long yet
      if (!custom) return whisper("That looks like a number. Put it in the `number` box.");
      options.id = readNumber(options.id) ?? "?"; // its 25 boxes are all Discord allows, so there both share one
    }
    if (options.id && !/^[0-9a-f]{6,9}$/i.test(options.id)) {
      return whisper("That doesn't look like a flight ID. It should look like `4333002e`.");
    }
    if (options.time && !/^(\d{4}-\d\d-\d\d[ T])?\d{1,2}:\d\d$/.test(options.time)) {
      return whisper("Write the time like `07:30`, or `2026-12-31 07:30` with the date. It's in UTC.");
    }
    if (command.run === "flightvideo") {
      for (const name of ["from", "to"]) {
        if (options[name] && !isTime(options[name])) {
          return whisper(`Write \`${name}\` like \`07:30\`, or \`2026-12-31 07:30\` with the date. It's in UTC.`);
        }
      }
      options.boxes = JSON.stringify({ from: options.from, to: options.to });
    }
    if (options.photo) { // the option is only a number, the picture itself is listed separately
      const file = interaction.data.resolved?.attachments?.[options.photo];
      if (!/^image\/(jpeg|png|webp)/.test(file?.content_type ?? "")) return whisper("The photo has to be a JPG, PNG or WEBP picture.");
      options.photo = file.url;
    } else if (options.copyright) return whisper("The copyright is for your own photo, so add a photo too.");
    if (custom) { // the rest travels together, custom.py checks it
      const { id, time, view, photo, copyright, ...boxes } = options;
      options.boxes = JSON.stringify(boxes);
    }
    ctx.waitUntil(wakeGitHub(interaction, command, options, env));
    return answer({ type: 5 }); // "thinking…" until GitHub fills in the answer
  },
};
