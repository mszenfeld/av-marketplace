import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import type * as Zod from "@oh-my-pi/omptype/zod";
import type { ExtensionAPI, ExtensionContext } from "@oh-my-pi/pi-coding-agent";

const TITLE = "l0";
const PLAN_NAME = `${TITLE}-plan.md`;
const PLAN_URL = `local://${PLAN_NAME}`;
const RECORDS_OFF = '{"records":false,"warning":null}';

type ZodModule = typeof Zod;

type Step =
	| { op: "write"; content: string }
	| { op: "review"; provider: string; model: string; findings: unknown[] }
	| { op: "propose" };

type Tool = {
	name: string;
	execute(id: string, params: { title: string }, signal: undefined, onUpdate: undefined, ctx: ExtensionContext): Promise<unknown>;
};
type ToolCall = (
	event: { toolName: "propose"; input: { title: string } },
	ctx: ExtensionContext,
) => Promise<{ block?: boolean } | undefined>;

async function loadOmp(): Promise<ZodModule> {
	// Static imports would fail before the driver can report a missing OMP environment with exit code 3.
	const [zod] = await Promise.all([
		import("@oh-my-pi/omptype/zod"),
		import("@oh-my-pi/pi-coding-agent/internal-urls/local-protocol"),
		import("@oh-my-pi/pi-coding-agent/plan-mode/approved-plan"),
		import("@oh-my-pi/pi-coding-agent/plan-mode/plan-files"),
		import("@oh-my-pi/pi-coding-agent/session/messages"),
		import("@oh-my-pi/pi-natives"),
	]);
	return zod;
}

function asObject(value: unknown): Record<string, unknown> | undefined {
	return typeof value === "object" && value !== null && !Array.isArray(value) ? value as Record<string, unknown> : undefined;
}

function hasWellFormedStrings(value: unknown): boolean {
	if (typeof value === "string") return value.isWellFormed();
	if (Array.isArray(value)) return value.every(hasWellFormedStrings);
	const object = asObject(value);
	if (object) {
		for (const key in object) {
			if (!key.isWellFormed() || !hasWellFormedStrings(object[key])) return false;
		}
	}
	return true;
}

function readSteps(path: string): Step[] {
	const recording = asObject(JSON.parse(readFileSync(path, "utf8")));
	const input = asObject(recording?.input);
	const plans = asObject(input?.plans);
	if (!plans || !Array.isArray(input?.steps)) throw new Error("Expected input.plans and input.steps.");
	if (!hasWellFormedStrings(input)) throw new Error("Recording input contains a lone surrogate.");

	const steps: Step[] = [];
	let hasProposal = false;
	for (const [index, raw] of input.steps.entries()) {
		const step = asObject(raw);
		if (step?.op === "write" && typeof step.plan === "string" && Object.hasOwn(plans, step.plan)) {
			const content = plans[step.plan];
			if (typeof content === "string") {
				steps.push({ op: "write", content });
				continue;
			}
		} else if (step?.op === "review" && Array.isArray(step.findings) && typeof step.reviewer === "string") {
			const identity = /^([^/]+)\/(.+)$/.exec(step.reviewer);
			if (identity) {
				steps.push({ op: "review", provider: identity[1], model: identity[2], findings: step.findings });
				continue;
			}
		} else if (step?.op === "propose") {
			steps.push({ op: "propose" });
			hasProposal = true;
			continue;
		}
		throw new Error(`Unknown or invalid recording step at index ${index}.`);
	}
	if (!hasProposal) throw new Error("Recording must include a propose step.");
	if (!steps.some(step => step.op === "review")) throw new Error("Recording must include a review step.");
	return steps;
}

function reviewerStdout({ provider, model, findings }: Extract<Step, { op: "review" }>): string {
	return [
		{ type: "agent_start" },
		{
			type: "agent_end",
			messages: [{ role: "assistant", provider, model, content: [{ type: "text", text: JSON.stringify({ findings }) }] }],
		},
	].map(event => JSON.stringify(event)).join("\n");
}

function openFindings(plan: string): string[] {
	const labels: string[] = [];
	let inSection = false;
	let fence: string | undefined;
	for (const raw of plan.split("\n")) {
		const line = raw.trimEnd();
		const marker = /^ {0,3}(`{3,}|~{3,})(.*)$/.exec(line);
		if (fence !== undefined) {
			if (marker && marker[1][0] === fence[0] && marker[1].length >= fence.length && !marker[2].trim()) fence = undefined;
			continue;
		}
		if (marker) {
			fence = marker[1];
		} else if (/^#{1,2}\s/.test(line)) {
			inSection = line === "## Open review findings";
		} else if (inSection) {
			const label = /^- \[(blocker|concern|nit|edit|unreviewed)\](?:\s|$)/.exec(line)?.[1];
			if (label) labels.push(label);
		}
	}
	return labels;
}

async function replay(
	extension: (pi: ExtensionAPI) => void,
	zod: ZodModule,
	steps: Step[],
) {
	const root = mkdtempSync(join(tmpdir(), "l0-plan-review-"));
	try {
		const artifacts = join(root, "artifacts");
		const local = join(artifacts, "local");
		const plan = join(local, PLAN_NAME);
		mkdirSync(local, { recursive: true });
		const ctx = {
			cwd: root,
			sessionManager: {
				getBranch: () => [{ type: "mode_change", mode: "plan" }],
				getSessionId: () => "l0-session",
				getArtifactsDir: () => artifacts,
			},
			ui: { notify: () => {} },
		} as unknown as ExtensionContext;
		const registered: { review?: Tool; toolCall?: ToolCall } = {};
		const answers: string[] = [];
		extension({
			zod,
			on: (name: string, handler: ToolCall) => {
				if (name === "tool_call") registered.toolCall = handler;
			},
			registerTool: (tool: Tool) => {
				if (tool.name === "plan_review") registered.review = tool;
			},
			exec: async (command: string) => {
				const stdout = command === "omp" ? answers.shift() : RECORDS_OFF;
				if (stdout === undefined) throw new Error("Unexpected reviewer call.");
				return { stdout, stderr: "", code: 0, killed: false };
			},
		} as unknown as ExtensionAPI);
		const { review, toolCall } = registered;
		if (!review || !toolCall) throw new Error("Plan Review did not register its tool and tool_call hook.");

		let blocked = false;
		const params = { title: TITLE };
		for (const step of steps) {
			switch (step.op) {
				case "write":
					writeFileSync(plan, step.content);
					break;
				case "review":
					answers.push(reviewerStdout(step));
					await review.execute("l0-review", params, undefined, undefined, ctx);
					break;
				case "propose":
					blocked = (await toolCall({ toolName: "propose", input: params }, ctx))?.block === true;
					break;
			}
		}
		const saved = asObject(JSON.parse(readFileSync(join(artifacts, "plan-review-state.json"), "utf8")));
		const state = asObject(saved?.[PLAN_URL]);
		if (typeof state?.outcome !== "string" || !Number.isInteger(state.rounds)) throw new Error("Missing or invalid saved plan review state.");
		return {
			decision: blocked ? "reject" : "accept",
			state: { outcome: state.outcome, rounds: state.rounds },
			visible: { gate: blocked ? "blocked" : "open", open_findings: openFindings(readFileSync(plan, "utf8")) },
		};
	} finally {
		rmSync(root, { recursive: true, force: true });
	}
}

async function main(): Promise<number> {
	let zod: ZodModule;
	try {
		zod = await loadOmp();
	} catch (error) {
		console.error(`Cannot load OMP replay dependencies: ${error}`);
		return 3;
	}
	const [entrypoint, recording] = process.argv.slice(2);
	if (!entrypoint || !recording) {
		console.error("Usage: bun --no-install l0_plan_review.ts <entrypoint-dir> <recording.json>");
		return 4;
	}
	let steps: Step[];
	try {
		steps = readSteps(recording);
	} catch (error) {
		console.error(`Cannot load recording: ${error}`);
		return 4;
	}
	const { default: extension } = await import(resolve(entrypoint, "plan-review.ts"));
	console.log(JSON.stringify(await replay(extension, zod, steps)));
	return 0;
}

try {
	process.exitCode = await main();
} catch (error) {
	console.error(`Plan Review replay failed: ${error}`);
	process.exitCode = 1;
}
