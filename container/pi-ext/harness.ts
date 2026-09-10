/**
 * harness - the agent's one-way channel for reporting that the TOOLING is
 * broken, as distinct from the fortress being in trouble.
 *
 * This is the executive half of what /opt calls dwarf-voice.ts. The other half
 * of that file (dwarf_dossier, dwarf_roster) exists so a model can speak in a
 * named dwarf's voice truthfully, and speaking is not this agent's job here:
 * it acts, and something else with access to the game's own record does the
 * telling. `dfk dwarf <name>` still reads the same facts out of the save for an
 * agent that needs them to decide something.
 */
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { Type } from "typebox";
import { execFile } from "node:child_process";

const DFK = process.env.DFK_BIN || "/app/dfkit/dfk";

function run(args: string[]): Promise<string> {
	return new Promise((resolve) => {
		execFile(DFK, args, { timeout: 90000, maxBuffer: 4 << 20 }, (_err, stdout, stderr) => {
			resolve(`${stdout ?? ""}${stderr ?? ""}`.trim());
		});
	});
}

export default function harnessExtension(pi: ExtensionAPI) {
	// Where OpenRouter lives, from this container's point of view.
	//
	// Deployed, the container has NO internet: `enableInternet` is false and the
	// only way out is the Worker's outbound interception, which is addressed as a
	// plain-HTTP virtual host (the same shape `saves.internal` already uses for
	// R2). So the deployed side sets OPENROUTER_BASE_URL to that host and the
	// Worker forwards to the real https://openrouter.ai.
	//
	// Unset locally, where Docker has ordinary internet and pi's own default is
	// right. Overriding a built-in provider's baseUrl is a documented pi feature;
	// nothing else about the provider changes.
	const baseUrl = process.env.OPENROUTER_BASE_URL;
	if (baseUrl) pi.registerProvider("openrouter", { baseUrl });

	// Escalation, deliberately one-way.
	//
	// The point is that a builder can later see what the agent was fighting,
	// without reconstructing it from an hour of transcript. The failure this must
	// not create is an agent that files a report and then waits for someone to
	// answer or to fix the harness mid-game. Nobody is listening while the game
	// runs, so the description and the returned text both say so plainly.
	pi.registerTool({
		name: "report_harness_issue",
		label: "Report Harness Issue",
		description:
			"File a problem with the TOOLING (dfk, the scripts, the game bridge) for a " +
			"human builder to read after this game is over. This is one-way: nothing " +
			"replies, nobody is reading it while you play, and the harness will not " +
			"change during this session. File it in one line and immediately carry on " +
			"and work around the problem yourself. Never wait for an acknowledgement, " +
			"never file the same issue twice, and never treat filing as having fixed " +
			"anything. Use it for tooling that is missing, misleading or broken - not " +
			"for things happening inside the fortress, which are the game working.",
		promptSnippet: "Report a tooling problem (one-way, no reply)",
		promptGuidelines: [
			"File when the HARNESS is the obstacle: a verb that lies, is missing, or gives you no way to see something the game knows.",
			"Do not file for in-game setbacks. A cancelled job, a dead dwarf or a failed order is the game, not the tooling.",
			"After filing, continue immediately. No answer is coming and none is needed.",
		],
		parameters: Type.Object({
			problem: Type.String({
				description:
					"What you were trying to do, what the tooling did instead, and what would have helped. One or two sentences.",
			}),
		}),
		async execute(_id: string, params: any) {
			const text = await run(["report", String(params.problem).slice(0, 1200)]);
			return {
				content: [
					{
						type: "text",
						text:
							(text || "filed") +
							"\n\nThis is recorded and finished with. Continue playing now.",
					},
				],
			};
		},
	});
}
