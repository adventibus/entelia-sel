# acme-pdf: an independent Worker Package

The extensibility check of production.md D: a package written outside Entelia and SEL, with the
SDK and the SEL library alone. It is built as a wheel, installed in an environment of its own,
hosted by its own Worker, composed into an authorized registry by the operator's definition, and
discovered and used by the General Agent. Nothing in Entelia or SEL names it.

```sh
python ../../scripts/artifacts.py add <out> .   # wheel, hashed lockfile, environment, catalog
```

## Answer every request you can decide

`invoke` returns an answer for every request whose outcome it knows: bad input is `refused`
(here `bad_request`, `not_a_pdf`), never an exception. An exception means "no answer now": the
Worker retries the same request, and the executor's other callers wait behind it. Raise only for
conditions that pass, such as a backend that cannot be reached. The reference deployment found the
first version raising on a PDF whose pages do not load; it now answers `not_a_pdf`.
