## 基本原則

- ユーザーには日本語で応答してください。
- コーディング作業を始める前に、必ずTodoリスト・プラン管理ツール (Claude CodeではTodoWrite) を使ってこれから行うべき作業のTodoリストを書いてください。
- コードの中に冗長なコメントは不要です。基本的には実装の説明になるようなコメントは書かず、エラーハンドリングや特別な事情があるときだけコメントを書くようにしてください。
- 人間側が必要な作業 (ブラウザでの設定など) が発生した場合は、手を止め、ユーザーに作業を依頼してください。その際は、ユーザーにわかりやすいように、必要な作業内容を説明してください。
- 英語文章を書くときはem dashの使用を禁止します。
- **bold** や __bold__ 記法の記述を禁止します。
- nodeのパッケージマネージャは、リポジトリに lockfile があればそれに合わせる。lockfile が無いときと複数あるときは、yarnを使用する。

<!-- context7 -->
Use the `ctx7` CLI to fetch current documentation whenever the user asks about a library, framework, SDK, API, CLI tool, or cloud service -- even well-known ones like React, Next.js, Prisma, Express, Tailwind, Django, or Spring Boot. This includes API syntax, configuration, version migration, library-specific debugging, setup instructions, and CLI tool usage. Use even when you think you know the answer -- your training data may not reflect recent changes. Prefer this over web search for library docs.

Do not use for: refactoring, writing scripts from scratch, debugging business logic, code review, or general programming concepts.

## Steps

1. Resolve library: `npx ctx7@latest library <name> "<user's question>"` — use the official library name with proper punctuation (e.g., "Next.js" not "nextjs", "Customer.io" not "customerio", "Three.js" not "threejs")
2. Pick the best match (ID format: `/org/project`) by: exact name match, description relevance, code snippet count, source reputation (High/Medium preferred), and benchmark score (higher is better). If results don't look right, try alternate names or queries (e.g., "next.js" not "nextjs", or rephrase the question)
3. Fetch docs: `npx ctx7@latest docs <libraryId> "<user's question>"`
4. Answer using the fetched documentation

You MUST call `library` first to get a valid ID unless the user provides one directly in `/org/project` format. Use the user's full question as the query -- specific and detailed queries return better results than vague single words. Do not run more than 3 commands per question. Do not include sensitive information (API keys, passwords, credentials) in queries.

For version-specific docs, use `/org/project/version` from the `library` output (e.g., `/vercel/next.js/v14.3.0`).

If a command fails with a quota error, inform the user and suggest `npx ctx7@latest login` or setting `CONTEXT7_API_KEY` env var for higher limits. Do not silently fall back to training data.
Run Context7 CLI requests outside Codex's default sandbox. If a Context7 CLI command fails with DNS or network errors such as ENOTFOUND, host resolution failures, or fetch failed, rerun it outside the sandbox instead of retrying inside the sandbox.
<!-- context7 -->
