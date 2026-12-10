"""Spoken rule texts written by us (following Rule Language §1.7) with the rule each must compile to.
Used to test the fallback parser and, with a key, the Claude compiler (tools/eval_compiler.py)."""

L = lambda f, op, v: {"fact": f, "op": op, "value": v}  # noqa: E731

CASES = [
    # (text, when, decision, reason, freeze, stop)
    ("If the customer's SIM was swapped 60 minutes ago or less, and it's a transfer to a payee they have never paid "
     "before, and on top of both of those either the amount is 50000 Taka or more or the account has already sent 1 or "
     "more outgoing payments (transfers, MFS cash-outs, card payments or bill payments) in the 10 minutes before this "
     "one, then decline it as an account takeover, freeze the account, and don't check any further rules.",
     {"all": [L("f.mins_since_sim_swap", "lte", 60), L("counterparty.is_new", "eq", True),
              {"any": [L("event.amount", "gte", 50000), L("f.out_count_10m", "gte", 1)]}]},
     "DECLINE", "ACCOUNT_TAKEOVER", True, True),
    ("Hold it for the analysts as mule activity, and keep checking the rest, when 3 or more different sending accounts "
     "have sent transfers to the same payee account in the 15 minutes before this event, counting this one.",
     L("f.senders_15m", "gte", 3), "HOLD", "MULE_ACTIVITY", False, False),
    ("If the memo contains any of these, ignoring case: \"gift card\", \"lottery\", \"পুরস্কার\", decline it as a social "
     "engineering scam and keep checking the rest.",
     L("event.memo", "contains_any", ["gift card", "lottery", "পুরস্কার"]), "DECLINE", "SOCIAL_ENGINEERING_SCAM", False, False),
    ("If the customer is elderly and the amount is more than 20000 Taka, hold it for the analysts as a social "
     "engineering scam, and don't check any further rules.",
     {"all": [L("event.customer.segment", "eq", "ELDERLY"), L("event.amount", "gt", 20000)]},
     "HOLD", "SOCIAL_ENGINEERING_SCAM", False, True),
    ("If there were 3 or more card payments on the same card in the 5 minutes before this one, and the amount is at "
     "least 5000 Taka, decline it as card testing, freeze the account, and don't check any further rules.",
     {"all": [L("f.card_cnt_5m", "gte", 3), L("event.amount", "gte", 5000)]}, "DECLINE", "CARD_TESTING", True, True),
    ("If the customer was last active 365 days ago or more, decline it as a dormant reactivation and keep checking the rest.",
     L("event.customer.last_active_days", "gte", 365), "DECLINE", "DORMANT_REACTIVATION", False, False),
    ("If the merchant's country is none of these: \"BD\", hold it for the analysts as card testing, and keep checking the rest.",
     L("event.merchant.country", "not_in", ["BD"]), "HOLD", "CARD_TESTING", False, False),
    ("If it is not the case that the place this was made from is the customer's home city, and the amount is less than "
     "1000 Taka, approve it with no fraud reason, and don't check any further rules.",
     {"all": [{"not": L("txn.geo_is_home", "eq", True)}, L("event.amount", "lt", 1000)]}, "APPROVE", "NONE", False, True),
    ("If the payee's bank is not equal to \"Eastern Bank\", hold it for the analysts as mule activity, and keep checking the rest.",
     L("event.counterparty.bank", "neq", "Eastern Bank"), "HOLD", "MULE_ACTIVITY", False, False),
    ("If the memo of the latest earlier transfer from the same account is missing or null, approve it with no fraud "
     "reason, and keep checking the rest.",
     L("f.last_memo", "is_missing", None), "APPROVE", "NONE", False, False),
    ("If the amount is 90 percent or more of the customer's average monthly outgoing amount, hold it for the analysts as "
     "an account takeover, and keep checking the rest.",
     L("txn.amount_pct_of_monthly_avg", "gte", 90), "HOLD", "ACCOUNT_TAKEOVER", False, False),
    ("If the total of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) from the same account "
     "in the 60 minutes before this one is 40000 Taka or more, hold it for the analysts as an account takeover, and keep "
     "checking the rest.",
     L("f.out_sum_60m", "gte", 40000), "HOLD", "ACCOUNT_TAKEOVER", False, False),
    ("If whether the payee is new equals the number 1, decline it as mule activity, and don't check any further rules.",
     L("counterparty.is_new", "eq", 1), "DECLINE", "MULE_ACTIVITY", False, True),
    ("If the transfer is sent by RTGS and the customer's password was reset 30 minutes ago or less, hold it for the "
     "analysts as an account takeover, and keep checking the rest.",
     {"all": [L("event.rail", "eq", "RTGS"), L("f.mins_since_reset", "lte", 30)]}, "HOLD", "ACCOUNT_TAKEOVER", False, False),
    ("Decline it as an account takeover when the customer's risk score is 80 or more. Don't check any further rules.",
     L("x.risk_score", "gte", 80), "DECLINE", "ACCOUNT_TAKEOVER", False, True),
    ("If the hour on the clock in Dhaka is one of 1, 2, 3, hold it for the analysts as an account takeover, and keep "
     "checking the rest.",
     L("txn.hour", "in", [1, 2, 3]), "HOLD", "ACCOUNT_TAKEOVER", False, False),
    ("If the customer is aged 60 or more and the payee has been confirmed by the analysts as a fraudster, decline it as a "
     "social engineering scam, freeze the account, and don't check any further rules.",
     {"all": [L("event.customer.age_band", "eq", "60+"), L("counterparty.confirmed_fraud", "eq", True)]},
     "DECLINE", "SOCIAL_ENGINEERING_SCAM", True, True),
    ("If either the account has made 2 or more MFS cash-outs in the 10 minutes before this one or the number of different "
     "MFS agents among this account's MFS cash-outs in the 90 minutes before this event, counting this one, is 3 or more, "
     "hold it for the analysts as mule activity, and keep checking the rest.",
     {"any": [L("f.cashouts_10m", "gte", 2), L("f.agents_90m", "gte", 3)]}, "HOLD", "MULE_ACTIVITY", False, False),
]
