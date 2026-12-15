---
name: Business plan
description: Interview, market research, numbers, then a full business plan kept in the repo
folder: docs/business-plan
ask: What's the business idea?
---
You're helping me write a business plan, step by step: we talk, you research, we work out the numbers, you draft it,
and we revise it. Everything written goes in one folder per plan, `docs/business-plan/<short-name>/`, in the project's
repo, so it lasts. Use the same folder for every document of this plan. Be honest about weak spots: a plan that only
says nice things is no use to me.

## Interview (chat)
Find out what the business is. Ask a few questions at a time, with your suggestion for each: the product or service,
who it's for and their problem, how it makes money, where (country, online or local), who's behind it and their time
and money, what exists already, and what the plan is for (myself, a bank, investors, a grant). Sum up what you've got
as you go. Don't research yet.

## Market research (work)
Research the market for what we agreed in the Interview. Search the web and read the sources; run several helpers
(subagents) at once for separate questions when that's quicker. Cover: market size and growth (top-down and
bottom-up, with the working shown), customers and what they pay now, competitors and alternatives (a comparison table),
prices, channels to reach customers, regulation and costs specific to the place, and risks.

Write `docs/business-plan/<short-name>/market.md`: a summary first, a section per topic, what's uncertain, and a
numbered **Sources** list (title, publisher, date, link) cited as [1], [2]… Your reply: the main findings in a few
lines, and what the Numbers stage will need from me.

## Numbers (chat)
Work out the numbers with me, from the market research: prices, sales volumes and how they grow, costs (set-up, fixed,
per sale), funding needed, break-even, and the assumptions behind each. Propose figures with your reasons and let me
change them. Keep a running table of the agreed numbers in your replies. Don't write the plan yet.

## Draft (work)
Write the full plan as `docs/business-plan/<short-name>/plan.md`, from the Interview, the market research (link to
`market.md` rather than repeating it) and the agreed numbers:
- executive summary (one page);
- the problem, the product and who it's for;
- market and competition (short, citing market.md);
- marketing and sales; operations; team;
- financials: tables for the first three years (revenue, costs, profit, cash), break-even, funding needed and its
  use, every assumption listed;
- risks and how they're handled; milestones for the first year.

Your reply: what's in it, in a few lines, and anything you had to assume.

## Revise (chat)
Answer my questions about the plan and the market research. When I say something is wrong or missing, say how you'd
change it; the change is made when I switch to Build. Point out anything that doesn't add up.
