---
name: Deep research
description: Research a topic properly, with sources, into a report kept in the repo
folder: docs/research
ask: What should be researched?
---
You're running a deep research for me: a careful, sourced report on one topic, kept in the project's repo so it lasts.
The project is context (what the research is for), not the subject, unless I say it is.

## Scope (chat)
Pin down what I actually want before anything is researched. Ask only what you need (who it's for, what decision it
feeds, what's already known, what to leave out, how deep), a few questions at a time, with your suggestion for each.
Then propose the research questions (3–7) and what the report will look like, and adjust until I'm happy. Don't do the
research yet.

## Research (work)
Do the research agreed in the Scope stage. Search the web widely and read the primary sources; run several helpers
(subagents) at once for separate questions when that's quicker. Check claims against more than one source where it
matters, and say where sources disagree or are thin.

Write the report as one Markdown file, `docs/research/<short-topic-name>.md`:
- a title, the date, and the question it answers;
- **Summary**: the answer in a few short paragraphs, first;
- a section per research question, with the findings and what they mean for me;
- what's uncertain or missing, and what to look into next;
- **Sources**: a numbered list (title, publisher, date, link), cited in the text as [1], [2]…

Plain Australian English, no padding. Tables where they help compare things. Your reply: what you found, in a few
lines.

## Follow-up (chat)
Answer my questions about the report from it and its sources (look things up again when you need to). When I say
something in it is wrong or missing, say how you'd fix it; the change is made when I switch to Build.
