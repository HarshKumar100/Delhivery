# Discovery: COD NDR Rescue Agent

## 1. What the client actually needs

In the kickoff, Ritu, Karan and Fatima described one problem from three sides. About 18 percent of COD orders fail on the first attempt. A 40 person desk in Gurugram works these cases from a spreadsheet and reaches only about 35 percent of customers. Every order that goes back costs INR 150 to 200 in RTO.

The targets are clear. Reach the customer within 30 minutes of a failed attempt. Bring RTO down from 31 percent to below 24 percent. Get reattempt success above 70 percent. Keep the median resolution time under two hours. Keep the cost below INR 10 per rescued shipment, or finance will ask questions.

The real problem is not the conversation. It is that a failed order sits in a spreadsheet and nobody knows it exists. Any solution that waits for a human to start it has not solved the client's problem.

Three assumptions we made. The brief cites 18 percent first-attempt failure across the network and 31 percent RTO on pilot brands, so we treated 18 percent as incidence and 31 percent as the pilot baseline. About 30 percent of sample events have no preferred language, so we open in English and switch on the customer's first reply. Webhooks drop events, so polling is the source of truth.

## 2. What we built

The agent polls the TMS for new NDR events on its own, page by page, because Karan said webhooks are not reliable. When a new failed order appears, it opens a conversation for that customer in their own language and script: Roman Hinglish, Devanagari, Tamil and Roman Tamil.

It handles four outcomes. Reschedule the delivery. Correct the address. Switch the order to prepaid. Or confirm RTO when the customer does not want the order. The result is written back to the TMS, so the delivery team sees it without anyone copying data.

The ops console shows every conversation, the outcome, whether the TMS write succeeded, and the metrics the client asked for. A human can take over any chat. Voice works in the browser using speech recognition and speech output. It is not a phone call, and the customer still has to open a link. We state this plainly because it is the biggest gap between this pilot and production.

## 3. How it works

The LLM is only the mouth. Python is the brain. The model understands what the customer means and writes a reply in their language. Every decision is made by Python code.

Pincode format and serviceability, date and slot validation, STOP detection, address extraction, the opening message, the reminder and the confirmation message are all Python. None of them call the model. The model is called once per customer message, and not at all after opt-out or human takeover.

Writes to the TMS carry an idempotency key, so a retry cannot reschedule the same order twice. Our own rate limit is 28 requests a minute across polling, checks and writes, below the 30 the client specified. The website is MERN with MongoDB Atlas, 【entity-Express¦canonical_name=Express】 and React. The agent is Python FastAPI. React only talks to 【entity-Express¦canonical_name=Express】.

## 4. Privacy and legal

Fatima was explicit: customer numbers must not go to a third-party AI. We use Groq, which is a third party, so we audited what we were sending.

The audit found a real problem. The customer's raw message, the previous six messages, and the pending address as JSON, including house line and landmark, were all going to Groq. That broke the client's legal rule.

Now every message is cleaned before it leaves. A customer writing their flat, building, landmark, city, pincode and phone number sends only this: [ADDRESS], Pune, 411021, and [PHONE]. Name and AWB are removed too. City and pincode stay, because on their own they do not identify a house or a person, and the model needs them to understand the reply. Address extraction is done by Python, and the confirmation showing the full address is built from a Python template, so the address never reaches the model but the customer still sees it.

Phone numbers are stored only as a keyed hash. The ops console shows the last four digits. One limit remains: if a customer writes only an unusual building name with no word like flat, tower or near, our cleaning may miss it.

## 5. Numbers we measured

These are measured, not estimated. In a live test, a new NDR was picked up and the customer was reached in 1.8 minutes, against a 30 minute target. A second poll created no duplicate conversation.

| What | Client target | What we measured |
| --- | --- | --- |
| Time to reach customer | Under 30 minutes | 1.8 minutes in a live test |
| Cost per rescued shipment | Under INR 10 | INR 0.092 in one rescued chat |
| Language and script | Customer's own | 7 of 7 live cases correct |
| RTO rate | 31 percent to below 24 percent | Needs a real pilot |
| Reattempt success | Above 70 percent | Needs a real pilot |

One rescued chat cost INR 0.092, about 9 paise, against a target of INR 10. That is two model calls, 1,594 input tokens and 777 output tokens, priced at USD 0.33 and USD 0.71 per million tokens for openai/gpt-oss-120b, converted at an assumed INR 85 per dollar. Price is a setting, not hardcoded, and if it is missing the console says not configured rather than showing zero. RTO confirmations are not counted as rescued.

Language was checked with live calls in seven cases: Roman Hinglish, Devanagari, Tamil, Roman Tamil, opt-out, no money, and wrong address. All seven replied in the customer's script with no false promise. The test suite has 74 passing tests.

We cannot measure RTO reduction or reattempt success without a real pilot, so we do not claim them.

## 6. What we got wrong and fixed

The model we started with, llama-3.3-70b-versatile, had been retired for free and developer accounts. Every message was making a failed 404 call before falling back. We moved to openai/gpt-oss-120b as primary and removed the retired model from the fallback list and the README.

Address and phone were reaching Groq, described above. That was the most serious fault we found.

After testing STOP, every new order was being treated as opted out, because the sandbox gives every customer the same dummy phone number. Our first fix disabled the opt-out check for sandbox orders, which created the opposite risk of messaging someone who had opted out. We fixed it properly by identifying a customer by phone and name together. In a live test, the opted-out customer got no second message and a different customer on the same number did.

The median resolution time once showed 14 hours 39 minutes because overnight open chats were counted. Chats open longer than two hours are now excluded and the card says how many were excluded. The opening message also greeted a customer by a test surname. It now uses the first name only, and no name when the name looks like test data.

## 7. Limits of this pilot

Seeded sample orders are skipped by name prefix. A real order starting with the same prefix would be skipped too. In production this should be filtered by tenant or date, not by name.

Voice is browser based, not a phone call or WhatsApp. The customer must open a link, which is exactly the friction the client wants to remove.

Address cleaning depends on recognising words like flat, building and near. An unusual building name written alone can slip through. The dollar rate is assumed, not live. One fallback model has no price configured, so if it runs the console reports those calls as unpriced instead of guessing.

Finally, sandbox customers share a dummy phone number, so opt-out behaviour in production will differ from what we could test.

## 8. What we would do next

First, reach the customer where they already are: a phone call or WhatsApp, with no link to open. That is the change most likely to move the 35 percent contact rate.

Second, replace the sample order name filter with a tenant or date filter, and improve address cleaning so it does not depend on keywords.

Third, cut cost and delay further. Output tokens were 423 and 354 for short replies, which means the model is spending tokens thinking. Common replies such as STOP, yes, no and tomorrow morning can be handled by Python without calling the model at all. Cost is already about 9 paise, so this is about speed as much as money.

Fourth, run a small real pilot and measure the two numbers that matter: RTO rate and reattempt success. Everything else we built is in service of those.