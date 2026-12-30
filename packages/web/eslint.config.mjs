export default [
  {
    ignores: ["dist/**", "node_modules/**", "coverage/**"],
  },
  {
    files: ["src/**/*.{js,ts,vue}", "tests/**/*.cjs"],
    rules: {
      "no-eval": "error",
      "no-implied-eval": "error",
    },
  },
];
