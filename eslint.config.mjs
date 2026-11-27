// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
// @ts-check
/**
 * Repo-wide ESLint flat config — used by the dev-only quality runner (`npm run checks`).
 *
 * This is a REPORT config, not a gate: `scripts/quality/dev-checks.sh` runs it and records findings, and
 * never fails the build on them. It is deliberately separate from the per-workspace configs
 * (`infra/eslint.config.mjs`, `frontends/assist/eslint.config.mjs`,
 * `frontends/legacy-console/eslint.config.mjs`), which remain the ones used by
 * `npm run lint -w <workspace>` and are left untouched.
 *
 * IMPORTANT — the runner must invoke ESLint as `eslint --no-config-lookup -c eslint.config.mjs .`.
 * ESLint 10 resolves configuration per-directory (nested config lookup), so a plain `eslint .` from
 * the repo root silently hands `infra/**` to `infra/eslint.config.mjs` and the SPA to its own
 * config, and THIS file would then never apply to either — the security rules below would report
 * nothing while still appearing to run. Pinning the config with `-c` and disabling lookup is what
 * makes the repo-wide single-pass scan real. Verified: without those flags every `.ts` file also
 * fails to parse, because the per-workspace configs do not set `parserOptions.tsconfigRootDir`.
 *
 * Deliberately UNTYPED (no `projectService` / `recommendedTypeChecked`): type-aware linting would
 * need a TS program per workspace and is several times slower. Real type safety is enforced
 * separately by `tsc --noEmit` per package, which the runner executes as its own check.
 *
 * Extension note: this file must stay `.mjs`. The repo's `.gitignore` ignores `*.js` wholesale
 * (only `jest.config.js` is excepted), so an `eslint.config.js` would be silently untracked.
 */
import { fileURLToPath } from 'node:url';
import eslint from '@eslint/js';
import tseslint from 'typescript-eslint';
import security from 'eslint-plugin-security';
import reactHooks from 'eslint-plugin-react-hooks';
import prettier from 'eslint-config-prettier';
import globals from 'globals';

/**
 * Anchor the parser at the repo root. Required (not cosmetic): this monorepo has four candidate
 * tsconfig roots — `.`, `infra/`, `frontends/assist/`, `frontends/legacy-console/` — and
 * typescript-eslint refuses to guess between them, failing every `.ts` file with "No
 * tsconfigRootDir was set". Resolved from this
 * file's own URL rather than `import.meta.dirname`, matching the Node release range in package.json.
 */
const tsconfigRootDir = fileURLToPath(new URL('.', import.meta.url));

export default tseslint.config(
  {
    ignores: [
      '**/node_modules/**',
      '**/dist/**',
      '**/build/**',
      '**/cdk.out/**',
      // The runner's own report output.
      'out/**',
      // Python virtualenvs / caches — they contain vendored JS we do not own.
      '**/.venv/**',
      '**/.venv*/**',
      '**/__pycache__/**',
      // Generated declaration files (the one committed `.d.ts` is a triple-slash reference stub).
      '**/*.d.ts',
    ],
  },

  eslint.configs.recommended,
  ...tseslint.configs.recommended,

  /**
   * Static application security testing for JS/TS.
   *
   * Rules are enabled explicitly rather than via `security.configs.recommended` so the set we run
   * is visible and reviewable here. Severities split by signal quality: unambiguous findings are
   * errors, heuristics that need human judgement are warnings.
   */
  {
    plugins: { security },
    rules: {
      // Unambiguous — these patterns are dangerous essentially whenever they appear.
      'security/detect-eval-with-expression': 'error',
      'security/detect-disable-mustache-escape': 'error',
      'security/detect-buffer-noassert': 'error',
      'security/detect-new-buffer': 'error',
      'security/detect-no-csrf-before-method-override': 'error',
      'security/detect-pseudoRandomBytes': 'error',
      'security/detect-unsafe-regex': 'error',
      'security/detect-bidi-characters': 'error',

      // Heuristics: usually a real smell, but legitimate in build/IaC code that composes paths.
      'security/detect-child-process': 'warn',
      'security/detect-non-literal-fs-filename': 'warn',
      'security/detect-non-literal-regexp': 'warn',
      'security/detect-non-literal-require': 'warn',
      'security/detect-possible-timing-attacks': 'warn',

      // Intentionally OFF: fires on nearly every computed property access (`obj[key]`), which makes
      // the report unreadable. TypeScript's index-signature checking covers the real risk here.
      'security/detect-object-injection': 'off',
    },
  },

  /**
   * Shared TypeScript conventions, matching the existing per-workspace configs so the runner does
   * not report a different opinion than `npm run lint` does.
   */
  {
    files: ['**/*.{ts,tsx,mts,cts}'],
    languageOptions: {
      parserOptions: { tsconfigRootDir },
    },
    rules: {
      '@typescript-eslint/no-explicit-any': 'warn',
      '@typescript-eslint/explicit-function-return-type': 'off',
      '@typescript-eslint/no-unused-vars': ['error', { argsIgnorePattern: '^_' }],
    },
  },

  // CommonJS config files that ship as plain `.js` (e.g. `infra/jest.config.js`, the only committed
  // one). Needs `require`/`module` in scope, so it is parsed as script with Node globals.
  {
    files: ['**/*.{js,cjs}'],
    languageOptions: {
      ecmaVersion: 2022,
      sourceType: 'commonjs',
      globals: { ...globals.node },
    },
  },

  // ESM tooling files that run in Node (this config, the per-workspace configs, Vite config).
  {
    files: ['**/*.mjs', '**/vite.config.ts'],
    languageOptions: {
      ecmaVersion: 'latest',
      sourceType: 'module',
      globals: { ...globals.node },
    },
  },

  // The CDK app + Lambda-adjacent TypeScript: Node runtime.
  {
    files: ['infra/**/*.ts'],
    languageOptions: {
      ecmaVersion: 2022,
      sourceType: 'module',
      globals: { ...globals.node },
    },
  },

  /**
   * The two SPAs: browser runtime plus React rules. `react-hooks` is scoped here because they are
   * the only React code in the repo — applying it repo-wide would waste time on the CDK app.
   */
  {
    files: ['frontends/assist/src/**/*.{ts,tsx}', 'frontends/legacy-console/src/**/*.{ts,tsx}'],
    plugins: { 'react-hooks': reactHooks },
    languageOptions: {
      ecmaVersion: 'latest',
      sourceType: 'module',
      globals: { ...globals.browser },
    },
    rules: {
      'react-hooks/rules-of-hooks': 'error',
      'react-hooks/exhaustive-deps': 'warn',
    },
  },

  // These three files intentionally compose paths from directories they create or own. Keep this
  // exception in the report config rather than inline: infra's workspace ESLint config does not load
  // eslint-plugin-security, so an inline disable for this rule is itself an unknown-rule error there.
  {
    files: ['infra/lib/auth-stack.ts', 'infra/test/auth.test.ts', 'infra/test/livecoding.test.ts'],
    rules: { 'security/detect-non-literal-fs-filename': 'off' },
  },

  /**
   * MUST stay last: turns off every stylistic rule that would otherwise disagree with Prettier,
   * so formatting is owned by exactly one tool. Any config placed after this could re-enable a
   * conflicting rule.
   */
  prettier,
);
