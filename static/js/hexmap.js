/** Drawing hexes as SVG, for the map in the game and the preview of a new world. */

const SVG = "http://www.w3.org/2000/svg";
const SIZE = 22; // from the middle of a hex to a corner, in pixels
const WIDTH = Math.sqrt(3) * SIZE;

export const keyOf = ({ q, r }) => `${q},${r}`;

export function svg(tag, attributes = {}, text) {
  const node = document.createElementNS(SVG, tag);
  for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, value);
  if (text !== undefined) node.textContent = text;
  return node;
}

export const middle = ({ q, r }) => [WIDTH * (q + r / 2), 1.5 * SIZE * r];

/** The shape of a hex. With an inset, it is that many pixels smaller. */
export function hexShape(hex, attributes, inset = 0) {
  const [x, y] = middle(hex);
  const size = SIZE - inset;
  const points = [];
  for (let corner = 0; corner < 6; corner += 1) {
    const angle = (Math.PI / 180) * (60 * corner - 30);
    const [dx, dy] = [size * Math.cos(angle), size * Math.sin(angle)];
    points.push(`${(x + dx).toFixed(1)},${(y + dy).toFixed(1)}`);
  }
  return svg("polygon", { points: points.join(" "), ...attributes });
}

/** Make the map just large enough for these hexes. Returns its left and top edges. */
export function fitMap(map, hexes) {
  const spots = hexes.map(middle);
  const [xs, ys] = [spots.map(([x]) => x), spots.map(([, y]) => y)];
  const [left, top] = [Math.min(...xs) - WIDTH, Math.min(...ys) - 1.5 * SIZE];
  const width = Math.max(...xs) + WIDTH - left;
  const height = Math.max(...ys) + 1.5 * SIZE - top;
  map.setAttribute("viewBox", `${left} ${top} ${width} ${height}`);
  map.setAttribute("width", width);
  map.setAttribute("height", height);
  return { left, top };
}
