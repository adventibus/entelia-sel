# indep/model

An independent implementation of the Model contract (`docs/spec/executors/model.md` Part I), written from the
contract, `docs/spec/executors/README.md` and the Entelia SDK only, never from SEL's code. Types `indep.model` and its
timer child `indep.model.wait`. Backend: one OpenAI-compatible Chat Completions endpoint (`target.endpoint`); the
credential is the Worker's environment variable named by `target.key_env`. `src/indep_model-0.1.0.dist-info` lets a
Worker find the entry points with `src` on `PYTHONPATH` (as `tests/thirdparty`); `pip install` gives the same.
