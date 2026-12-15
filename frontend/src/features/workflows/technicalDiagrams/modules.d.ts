declare module "cd-wavedrom-render" {
  const render: (index: number, source: unknown, skin: unknown) => unknown;
  export default render;
}
declare module "cd-wavedrom-stringify" {
  const stringify: (tree: unknown) => string;
  export default stringify;
}
declare module "wavedrom/skins/default.js" {
  const skin: unknown;
  export default skin;
}
