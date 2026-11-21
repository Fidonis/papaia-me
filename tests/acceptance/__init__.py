"""Stack-agnostic suites: they take only addresses and test persons (TS-15 rule 2).

`module_check` checks one running module API against its declaration (ME-19);
`me_suite` drives the area in a stack the way a browser without scripts does
(ME-31). Both end with passed or failed and never print a token or a value.
"""
