# Research in Nexus

Nexus borrows three tools from experimental science: the laboratory notebook, pre-registration, and adversarial review. We use them for research done with language-model agents over a curated store. The notebook is the catalog and the memory together. Each mapping, proposal, verdict, and result is a catalog document linked to the paper it came from, and each reading is a memory entry. Pre-registration is one paragraph written before an experiment runs. It names the arms (the versions being compared), the single variable, the confounds (other differences that could explain the result), the statistic, and the result that would show the hypothesis wrong. Adversarial review is a second agent, briefed with the code and the design records, that reads a plan or a result and says which of its claims are false on inspection.

This is a method for reading papers and deciding what to build from them. It is not a research automation system. We needed three things. A reading had to outlive the session that did it. A proposal had to carry the result that would show it wrong, so the next experiment was obvious and not one option among five. A claim about our own system, made by an agent that had read a paper and not the schema, had to be checked before anyone acted on it. The sciences had all three in a form that was old, well understood, and cheap. Most people with a model and a store ask, read the answer, and decide. We chose the method because the plain approach kept failing in the same three ways, and each kind of failure had a known remedy.

This document covers the problem, how the suite applies the method, what we took from the sciences, what we left out, and what it changes for you. The worked case is one day of research on one paper. It is stored as a chain of linked documents and memory entries. The findings document at the end of the chain is where the method was written down. The public page, [Research with Nexus](https://hellblazer.github.io/nexus/research.html), shows what you say at each step and what you see.

## The problem: an agent reads fluently and wrongly

Claude with a curated store already does the plain thing well. It retrieves before it answers and names the chunk each claim came from. A question about a paper that is not in the store gets "not found", not an invented summary. Memory carries decisions between sessions, and the catalog links a design record to the code that implements it. The failures start where that stops.

Three failures sit at that edge. They share one source: retrieval snippets feel like reading.

First, a synthesis built from a paper's chunks produces a plausible plan with false premises. In the worked case, an agent proposed reusing a telemetry table as a read-count signal. The table had no document identity in any column. The agent also proposed a design that one of our records had already built, and that record had rejected it by name. It proposed a validation gate over a field that held paraphrases, so there was nothing to validate. None of this is in any paper, and semantic search over prose cannot reach it.

Second, an experiment produces a correct number with a wrong explanation. The first write-up said the treated arm, the version that received the new payload, mostly answered wrongly. The raw log showed that forty-five of its fifty-six failures were no answer at all. That is a different finding, and nobody had read the answers.

Third, the source gets read through its derivatives. The reading was built from the paper's aspects (the structured fields the store extracts from each document), its chunks, and an extracted protocol. That the paper was a six-page position paper, with its protocol in an unpublished companion, came up only in the second round of critique.

Each of these has a remedy the sciences developed long ago. A plan is reviewed by someone who can inspect the system it describes. A result is recomputed from the data. A source is read in full. The method is those remedies, made mechanical enough that an agent does them by default.

## How the suite leverages it

The worked case ran on 2026-09-07 against a paper on ingest-time compilation for retrieval systems. It is recorded as six catalog documents linked to the paper, plus memory entries at each step. Seven gates ran, in this order.

1. **Index with every enrichment on, and read the log while it runs.** Three and a half minutes. Reading the log line by line found three lifecycle defects in the indexing pipeline that the summary line did not show.
2. **A first-pass mapping** of the paper onto the system, claim by claim. Two agents worked on the paper first: one read the full text, the other researched outside it. The mapping went to memory and to the store, with catalog links to the design records it touched.
3. **A research synthesis** by an agent briefed with the mapping, the linked records, the code paths, and a web check. It had to attach a falsifier and a cost to every proposal and include a do-nothing option. Five proposals came back.
4. **An adversarial critique** of the proposals by a second agent with access to the code, the schema changelogs, and the design records. It rejected three of the five as factually wrong about the system, not as premature. It also found one thing the synthesis had missed.
5. **A verdict document** that reduces the synthesis and the critique to what survived, and states the corrections to the mapping. It supersedes the mapping and the synthesis in the catalog.
6. **One experiment**, the one every surviving proposal depended on. It was designed and run the same day: aspects against chunks as the payload a reader receives, forty questions, paired counts.
7. **A methodology critique** of the experiment. The critic got the raw trial data and was told to recompute rather than read the summary. It found four defects in the write-up and one in the harness.

Gates four and seven did the most work. Gate three alone would have produced a plan with two false premises. Gate six alone would have produced a correct number with a wrong explanation attached. The same shape ran the next day on a second paper, with a pre-registration paragraph written first. The gate-seven critic returned not justified, with three defects. Each one was enough to stop anyone building on the result. The headline came from the way the questions were built. The leg that passed did not test the signal it claimed to test. Half the validity windows were wrong, though the ground truth was in the file being parsed.

The critic is the standing agent the suite runs on plans, designs, and code. What changed is the brief. It now gets paths to open and is told which claims to check against which artifact. It answers in a fixed format: the issues it found, the artifact that decides each, and an outcome of justified, partial, or not justified. Claude writes the verdict per proposal afterwards, as survives, survives with amendment, or rejected, reducing the critique and the synthesis to one document. The research agent is also a standing agent. Its brief changed too: it now asks for a falsifier and a cost on every proposal.

## What we borrowed

### The notebook

A laboratory notebook is written as the work happens and never rewritten, so a later reader can see what was known when. The catalog gives us a weaker version of that. Every document a step produces gets a permanent address, and the address is never reused. An update keeps the address and replaces the entry's fields, so earlier drafts survive only as documents of their own. A verdict that reduces two earlier documents `supersedes` them, and they stay where they were. Each document links to the paper with a `cites` or `comments` link, and the experiment links to the verdict before it with `relates`. A reader who opens the paper a year later can follow the supersedes link from the verdict back to the drafts. The methodology critic in the worked case rebuilt the whole chain from the links without being told it existed. The [catalog](xanadu-in-nexus.md) is the substrate under this. The permanent address is why the record outlives the session that made it.

### Pre-registration

Clinical trials, and much of psychology since the 2010s, register the design before the data exist: the hypothesis, the arms, the primary metric, the analysis, and what counts as a null result. A design chosen after seeing the data can be made to pass. So we ask for one paragraph before the experiment spends any budget, and every later check runs against it. The worked case had none. The critic later showed that one arm had changed two variables at once, which the design could not separate. The second experiment had one. The critic's most useful finding there was that the pre-registration disclosed a confound and got the fact wrong. A written design makes that kind of error visible. An unwritten one hides it.

### The falsifier

Popper's criterion is that a claim is scientific only if some observation could refute it. In our research brief, every proposal names the result that would show it is wrong. A proposal that cannot be wrong is recorded as an opinion. The brief asks for this, but nothing checks it yet. The request is why the experiment in the worked case was the obvious next step. It was the falsifier of the most expensive proposal, and the paper's own stated limitation named it.

### Adversarial review that reads the system

Journal peer review reads the manuscript. The review that catches the failures above reads the system: the schema, the changelog, and the alternatives section of the design record that rejected the idea. The critic gets paths, not the paper. The paper-side claims were all correct in the worked case. The system-side claims were the false ones. The critic's outcome field takes one of three values, so a reader can count what failed without reading the argument. The verdict document uses the same approach for each proposal.

### Recompute from the data

Recomputing a reported number from the recorded data found the largest defects. For that, the harness has to keep what a recompute needs: the exact text each arm received, the reader's structured flags, the cost of every model call, the seed, and the model identifiers. The first harness kept a summary table and document ids. Every later question about why a trial failed meant re-reading a live store that had moved. The requirement is now standing. A harness that produces only a summary table cannot be audited, so it is not finished.

## What we left out

**No automatic ingestion.** The store is curated. A person chooses, describes, indexes, and links each paper, or does it on a person's instruction. No crawler or feed adds papers. "Not in the store" is a result the method relies on, and it counts as one only because the contents were chosen.

**No agent chooses the direction.** The research agent reads and collects, the critic checks, and the person decides what to look at next and when to stop. Every gate returns to the person before the next one runs. The method automates the checks, not the judgment.

**No claim-level store.** The paper in the worked case argues for atomic claims with quote-exact provenance as the unit of retrieval. Our aspects are per document and paraphrased. The experiment showed that per-document paraphrase aspects are not a retrieval payload at all, by a margin no harness defect could reverse. It did not test claims. The claims layer is an open question, and its compile cost is now measured. It is not a plan.

**No automated grader validation.** A generated grader has to be checked against a human-labeled sample, and generated data has to be checked against its own generation contract. Both checks are cheap, and both are done by hand. A harness library that does them by default is designed, not built.

**No skill yet.** The seven gates, the two agent briefs, and the harness requirements are written down as a design of record, in the findings document and in memory. A `research-experiment` skill would carry them, and a harness library under `scripts/experiments/lib/` would replace the worked case's script. Both are proposed and waiting on a decision. For now the method is followed from the record, by hand. The public page shows the prompts that do it.

**No ranking of sources.** The outside research in the second gate checks the authors, the venue, and independent evaluations, and marks what it could not verify. It does not weigh a source by citation count or venue rank. A paper in the store can be wrong. Grounding says where a claim came from, so a person can judge the source.

## What it changes for you

Most of the time you say what you want and Claude does the step: index this, read this two ways, map it, propose, have the critic read it with the code, pre-register, run, recompute, render. What changes is what you can rely on afterwards. A reading is a memory entry you can open, with its claims marked sourced or unverified. A proposal comes with the result that would show it wrong, because the brief asks for one, so the next experiment is a decision, not a search. A claim about your system has been checked against the schema before you act on it. A number in a report reproduces from data the harness kept. A reader who was not present can follow the links from the paper through everything done with it. A session next year starts from that chain, not from the paper.

## Further reading

- [Research with Nexus](https://hellblazer.github.io/nexus/research.html), the public page: what you say at each step and what you see
- [Xanadu in Nexus](xanadu-in-nexus.md), the catalog's linking substrate that the notebook is built on
- [Querying guide](../querying-guide.md) and [plan-centric retrieval](../plan-centric-retrieval.md), how a question across papers is planned and answered
- [Working with RDRs](https://hellblazer.github.io/nexus/rdr.html), the design record that a decision to build ends in
- Nosek, B. A., Ebersole, C. R., DeHaven, A. C., Mellor, D. T. "The preregistration revolution." Proceedings of the National Academy of Sciences 115(11), 2018.
- Popper, K. *The Logic of Scientific Discovery.* 1959.
