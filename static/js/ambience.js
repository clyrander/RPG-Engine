/** Optional background sound that follows the ambience of the story. The player supplies the
 *  files; without any, there is no button. */

import { api } from "./api.js";

const $ = (selector) => document.querySelector(selector);
const button = $("#sound-button");

const SETTING = "ambience-sound"; // per device
const VOLUME = 0.35;
const FADE_MS = 2500;
const STEP_MS = 50;

let tracks = {}; // ambience -> address
let wanted = ""; // the ambience of the story
let current = null; // the sound that is playing or fading in
const fades = new Map(); // sound -> timer

const isOn = () => localStorage.getItem(SETTING) === "on";

/** Move the volume to a target, then run done. A new fade replaces an unfinished one. */
function fade(sound, target, done = () => {}) {
  clearInterval(fades.get(sound));
  const change = ((target - sound.volume) * STEP_MS) / FADE_MS;
  let left = Math.round(FADE_MS / STEP_MS);
  const timer = setInterval(() => {
    left -= 1;
    sound.volume = left > 0 ? Math.min(1, Math.max(0, sound.volume + change)) : target;
    if (left > 0) return;
    clearInterval(timer);
    fades.delete(sound);
    done();
  }, STEP_MS);
  fades.set(sound, timer);
}

function stop(sound) {
  fade(sound, 0, () => {
    sound.pause();
    sound.removeAttribute("src"); // stops the download too
  });
}

/** Browsers allow sound only after the player has done something on the page. */
function playAfterInput(sound) {
  const start = () => {
    removeEventListener("pointerdown", start);
    removeEventListener("keydown", start);
    if (current === sound) sound.play().catch(() => {});
  };
  addEventListener("pointerdown", start);
  addEventListener("keydown", start);
}

function update() {
  const address = isOn() ? tracks[wanted] : undefined;
  if (address === current?.dataset.address) return;
  if (current) stop(current);
  current = null;
  if (!address) return;
  const sound = new Audio(address);
  sound.dataset.address = address;
  sound.loop = true;
  sound.volume = 0;
  current = sound;
  sound.play().catch((error) => {
    if (error.name === "NotAllowedError") playAfterInput(sound);
  });
  fade(sound, VOLUME);
}

function showSetting() {
  button.setAttribute("aria-pressed", isOn());
  button.title = `Ambient sound: ${isOn() ? "on" : "off"}`;
}

/** Follow the story. A scene without a sound of its own is silent. */
export function showAmbience(ambience) {
  wanted = ambience ?? "";
  update();
}

export async function setUpAmbience() {
  button.addEventListener("click", () => {
    localStorage.setItem(SETTING, isOn() ? "off" : "on");
    showSetting();
    update();
  });
  showSetting();
  tracks = await api("GET", "/api/ambience");
  button.hidden = Object.keys(tracks).length === 0;
  update();
}
