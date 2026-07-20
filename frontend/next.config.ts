import type { NextConfig } from "next";
import path from "path";

const nextConfig: NextConfig = {
  output: "standalone",
  // Pin the workspace root (a stray lockfile in $HOME otherwise confuses inference).
  turbopack: { root: path.join(__dirname) },
};

export default nextConfig;
