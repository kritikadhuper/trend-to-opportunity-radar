# Trend-to-Opportunity Radar

## Problem Statement

Indian direct-to-consumer (D2C) skincare brands operate in a
competitive market where consumer interests and product preferences
change frequently.

Identifying emerging trends often requires manually checking search
interest, consumer discussions, and product feedback across multiple
sources. This process can be time-consuming and may lead to decisions
based on incomplete or outdated information.

## Project Objective

Trend-to-Opportunity Radar aims to build an automated market
intelligence system that identifies emerging skincare trends in India
and translates them into evidence-backed business opportunities.

## Target Users

- Indian D2C skincare brands
- Product and category managers
- Marketing and growth teams
- Business and market research analysts

## Key Questions

- Which skincare topics are gaining consumer interest?
- Is a trend growing, declining, or seasonal?
- What concerns and needs are consumers discussing?
- Which emerging trends may represent business opportunities?
- How strong and reliable is the available evidence?

## Proposed Solution

The system will collect and process market trend data and public
consumer feedback, calculate trend metrics, identify recurring
feedback themes, and score potential opportunities.

It will generate an evidence-linked report and dashboard to help
users understand market changes and make more informed decisions.

## Expected Outcome

A working market intelligence MVP that produces a structured,
repeatable skincare trend and opportunity report for India.

## Non-goals (what this tool does NOT do)
- It does not estimate market size or predict sales.
- Google Trends shows relative search interest, not search volume or demand in units.
- It does not scrape marketplaces (Amazon, Nykaa, Flipkart) — their terms prohibit it.

## Design rules
1. Code calculates every number. The LLM never computes or invents a metric.
2. The LLM only explains findings, and must cite evidence IDs for every claim.
3. Measured data and AI interpretation are always shown separately.