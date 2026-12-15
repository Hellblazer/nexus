# How New Research Shapes Nexus

In the course of developing Nexus we’ve accumulated a library of papers on information retrieval and the use of language models. We keep the papers in Nexus itself, along with the source code and the records of the design decisions we’ve made along the way.

When I’m reading a new paper, I often find myself going back to the alternatives we discussed in an old design record. We generally have a pretty good account of why we chose the approach we did. What I want to know, though, is why we gave up on the one I’ve just been reading about. Occasionally somebody has found a way around the very difficulty that persuaded us to drop it.

Sometimes we can use the result almost directly. More often we find that we can try a variation on the idea with the code and data we already have. It’s worth writing down where we departed from the authors’ approach. Six months later, when the subject comes up again, I’d like to be able to tell how much of the authors’ idea we actually tried.

In April 2026 a paper on managing collections of scholarly literature led us to change what Nexus remembers about each paper it indexes. In September a second paper suggested a use for that information we hadn’t anticipated. We still use the April design. We have a much better idea now of its limitations.

## What we wanted to remember about a paper

Suppose you’ve collected a few hundred papers on information retrieval and you’re interested in how several groups evaluated their work. You’d like to compare the results of experiments that used the same dataset. To begin with, you have to find out which papers used it.

A search for the name of the dataset will turn up a good many papers whose authors were acquainted with it. Some will mention it in a survey of related work. Some will explain why they didn’t use it. You can ask a language model to read the papers and sort that out for you. We could do that in Nexus, and we’d go through much the same exercise the next time somebody wanted to make a slightly different comparison.

In [AgenticScholar](https://arxiv.org/abs/2603.13774), Hai Lan and colleagues describe organizing a collection of scholarly papers in part by extracting information about the problems the authors were working on and the methods they used. What appealed to me was the prospect of doing some of that reading once, when a paper entered the collection.

In April we settled on five things we wanted to know about an experimental paper. What problem did the authors tackle and how did they go about it? What datasets did they use, what did they compare their method with, and what results did they report? We call the answers *aspects* of the paper. Once we have them we can look for a dataset in the field where we recorded its use in an experiment. We can still go back to the paper to check the extraction.

We expected the extraction to take a few seconds, so in the original design you waited for it to finish when you added a paper. Then we [tried it on ten papers](../../scripts/spikes/spike_rdr089_summary.json), three times apiece. Four of the papers gave us an embedded null byte error on every attempt. Even if we set those aside and look only at the eighteen successful runs, the median time was twenty-six and a half seconds.

I’m happy to wait half a minute for an analysis of a paper. Having to wait half a minute between papers when I’ve got a directory full of them to index is another matter. We put the work on a queue and let a background process pick it up. You can see the original assumption and the measurements that changed the design in [RDR-089](../rdr/rdr-089-structured-aspect-extraction-at-ingest.md). We shipped the change in [Nexus 4.14.2](../../CHANGELOG.md#4142---2026-04-26).

## How a second paper reopened the question

In September we read [RAG Deserves an Index](https://arxiv.org/abs/2608.20845), by Kyle Wild, Yusuke Takahashi and Asako Uraki. By then we’d had several months to get used to having the aspects available.

The authors were interested in how often a language model ends up reading the same material in the course of answering different questions. They proposed extracting individual claims when you index a document and keeping an exact quotation from the source with each claim. When a question comes along, the model can read the pertinent claims and quotations. Quite a lot of the original text may never have to go through the model again.

In April I wanted to find the papers that used a particular dataset. In September I wanted to know whether, having found a paper, we could answer a reader’s question from what we’d already extracted about it.

I could imagine that working very well for some questions. Ask which method the authors used and you’re asking for something we took the trouble to record. Ask which of the runs plotted in a figure excluded a particular set of observations and you’re depending on the person or model doing the extraction having thought that detail worth retaining.

Building an index of individual claims would take some work. Trying the same questions with the aspects we already had looked like something we could do that afternoon. I’m glad we tried it, although we spent a good part of the day finding out just what we had.

## Reading a paper with the code open

We choose the papers that go into the collection ourselves. A question that comes up in a design review may send us back through the references in a paper we’ve already read, and from there to a body of work we know very little about. When a search of our own library turns up nothing, that tells me something about our reading habits. I’d be reluctant to infer much about the state of the art.

We use the same agents to help us with this work that we use to build Nexus. These days I like to give one of them the full paper to read while another looks for related work and independent evaluations. I’m interested in where their accounts differ, particularly when it comes to what the authors actually demonstrated.

The way we got there is a little embarrassing. We’d been reading passages from the September paper, the aspects we’d extracted from it and an account of the experimental procedure. It took a second round of review to sort out which parts of that procedure were described in the six-page position paper in front of us and which belonged to a companion study.

There’s a qualification in the paper itself that mattered a great deal to us. On [page four](https://arxiv.org/pdf/2608.20845#page=4) the authors caution that the advantage of using claims didn’t always carry over when they let an agent use tools to retrieve material. Our agents use tools. Even a successful trial with a model reading text we handed it would have left us with another experiment to do.

### Checking what we think we know about Nexus

Our research agent came back with five proposals. One was to use the telemetry we already collected to estimate how often each document got read. It was an attractive suggestion. The more often a paper gets read, the easier it is to justify spending money on it up front.

The reviewer opened the schema. There wasn’t a column in the table that identified the document.

What bothers me about this oversight is how easy it was to check. We’d been quite particular about asking the agent to substantiate what it said about the authors’ work. We’d taken its word for what was in our own database.

There was still a perfectly reasonable proposal to consider. We could change the schema and start collecting read counts. That would have a cost, and it would tell us something about future use. It couldn’t tell us how often anybody had read a paper last month. I want that much of the discussion to survive in the record, because the next person to suggest collecting read counts may have an excellent reason to do it.

## What we learned from the experiment

Before we could compare anything we had to make sure we had aspects for the papers in the collection. We asked Nexus for a list of the papers that were missing them. The list came back empty.

We could have taken that to mean we were ready to go. When we counted the entries in the database, we found that only four of the fifty-eight papers had any aspects. We’d given the command a collection name it didn’t recognize, so it had checked none of them. We [fixed the command](https://github.com/Hellblazer/nexus/commit/db86de5d5070b62ff9991f5ca07515c504eb6df2) and ran the extraction over the outstanding papers.

We had a model generate two questions apiece from the text of twenty papers, along with an answer and a supporting quotation for each. A second model answered the questions, once with passages selected by the search and once with the aspects of the papers those passages came from. We repeated the comparison with more room for the reader to work. We used the same model for reading and grading, in separate calls.

With room for about 2,000 tokens, the grader accepted 30 answers out of 40 with passages and 11 with aspects. At 8,000 tokens the corresponding figures were 34 and 13. I was prepared to leave well enough alone on the strength of that difference. I was also curious about what the reader had missed.

### Going back to the answers

The [individual trials](../../scripts/experiments/out/isc_payload_ab_2026-09-07/results.jsonl) include a pair of questions about the paper *Reservoir Transformers*. One asked about the effect of leaving some layers of a transformer untrained. The other asked how many layers the encoder had in a particular translation experiment and how many of them were frozen.

With the aspects, the model did a creditable job of explaining the result. On the second question it said the material it had been given didn’t supply the numbers. With the original passages it found them in the caption of Figure 13.

We’d asked the model to say so if it couldn’t find the answer in the material we gave it. The grader counted that as a miss. For the purpose of deciding which material to give the reader, that seemed reasonable enough. For the purpose of explaining what had happened it made a considerable difference.

Our first account, written from the summary table, said that the model generally ventured an answer and got it wrong. A reviewer went back and read the replies. There were eighty attempts with aspects, forty at each allowance. Of the fifty-six the grader rejected, the reviewer counted forty-five in which the model said it couldn’t answer.

I’d be inclined to take a rather dim view of a reader that invented the dimensions of a transformer. If the reader tells me it can’t find them, I’d like to see what we gave it to read. We’d saved the identifiers of the papers and the text of the answers. We hadn’t saved the text we sent the reader. By the time we wanted it the collection had changed.

### The experiment we still owe ourselves

There’s a further complication. We used a search for passages to select the documents whose aspects we’d give the reader. A paper with a particularly good answer in one of its fields had no chance of contributing it unless a passage from that paper turned up in the search. In six of the eighty attempts with aspects, we ended up giving the reader no documents at all. Even allowing for those six, the difference between the two sets of results was substantial.

We did learn enough to make a decision about Nexus. We kept the aspects for filtering and grouping papers and continued to give the reader the original passages. Our experiment left open how well you could search the aspects themselves. And we still hadn’t tried what Wild and his colleagues proposed, extracting individual claims and preserving the exact wording that supported them.

If I were to take that up again, I’d start with the questions about details in the original papers. I’d like to know how many of those details survived extraction as claims, before spending much time on a new index. The [practical guide](https://hellblazer.github.io/nexus/research.html) includes a pair of answers you can judge for yourself and the records you need to check the comparison.

## Keeping a laboratory notebook

The design record is a natural place to look for the results of the work we did in April. We can point to the release, open the code and find out why there’s a queue. A Research, Design and Review record (RDR) ties that implementation to the evidence that persuaded us to build it.

In September the most interesting decision we made about the index left no trace in the code. Where would you look for the reasons?

### Starting from the paper

I’d start with the paper. We keep our reading notes in project memory and give the longer accounts of the work their own entries in the [catalog](xanadu-in-nexus.md). From the September paper you can follow links to our comparison with Nexus, the proposals, the critique and the decisions we made. You can also get to the original account of the experiment and the subsequent review that took issue with our interpretation of the numbers.

I want both accounts. The first one shows how easily we convinced ourselves that the model had ventured an answer. The second explains why we now ask the reviewer to read the replies. If we’d simply corrected the first account, that much of what we learned would have disappeared.

There’s a trap here for anyone accustomed to keeping a laboratory notebook. An entry in the catalog has a permanent address, but you can replace the contents at that address. When a later decision replaces an earlier proposal we save the decision as a separate document and link it to the proposal with `supersedes`. That way somebody coming along later can find out what we knew when we made up our minds.

### Deciding in advance what would persuade us

There’s a good reason experimentalists write down their expectations before they see the data. Once I’ve read the answers to the questions about *Reservoir Transformers*, I can give you an excellent account of why one question was so much easier than the other. I’d be interested in knowing how well I could have predicted that difference the day before.

We’ve borrowed a little of the discipline of pre-registration. Before a run we write a paragraph describing what we’ll vary, what else might account for a difference and how we’ll judge the result. We skipped that paragraph on September 7. The following day, on a different paper, we wrote it. We even anticipated a possible complication and got a fact about it wrong. This time the reviewer could point straight to the sentence.

### Knowing when to stop

We borrow a question from Popper and ask the person or agent proposing a change what observation would persuade them to drop it. I find this useful well before we get to an experiment, when we’re still deciding which of half a dozen plausible ideas to spend time on. The proposal to make use of existing read counts came with a check we could do almost immediately.

Sometimes a few minutes with the schema settle the question. Sometimes the cheapest experiment we can devise is good enough to rule out a change we were seriously considering. I see very little point in running a more elaborate experiment until we know which decision depends on it.

## Coming back to an old decision

Suppose another paper turns up tomorrow describing a particularly inexpensive way to extract claims with their supporting quotations. I can imagine remembering that we’d tried something of the sort and it had done rather badly. I doubt I’d remember the qualification about what we gave the reader.

That’s the value to me of keeping the investigation within reach of the paper. I can go straight back to the question we left open. If the new work has made that experiment cheap enough to run, we have a good reason to take it up again.

## Papers and project records

- Hai Lan and colleagues, [AgenticScholar: Agentic Data Management with Pipeline Orchestration for Scholarly Corpora](https://arxiv.org/abs/2603.13774), 2026.
- Kyle Wild, Yusuke Takahashi and Asako Uraki, [RAG Deserves an Index: Why Ingest-Time Compilation Beats Query-Time Interpretation](https://arxiv.org/abs/2608.20845), 2026.
- Brian A. Nosek and colleagues, *The preregistration revolution*, Proceedings of the National Academy of Sciences 115(11), 2018.
- Karl Popper, *The Logic of Scientific Discovery*, 1959.
- [The September comparison](../../scripts/experiments/out/isc_payload_ab_2026-09-07/summary.md) and [the program that ran it](../../scripts/experiments/isc_payload_ab.py).
- [Research with Nexus](https://hellblazer.github.io/nexus/research.html) walks through the investigation. [Working with RDRs](https://hellblazer.github.io/nexus/rdr.html) covers the design work that follows a decision to build.
- [Xanadu in Nexus](xanadu-in-nexus.md) explains the catalog. The [querying guide](../querying-guide.md) and [plan-centric retrieval](../plan-centric-retrieval.md) cover how Nexus answers questions.
