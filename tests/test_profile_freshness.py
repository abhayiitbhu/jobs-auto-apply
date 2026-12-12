import json
import os
from types import SimpleNamespace

from langchain_core.embeddings import Embeddings

from jobs_auto_apply import answers, embeddings, llm_answers  # noqa: F401  answers first: import cycle
from jobs_auto_apply.profile_data import stale_profile_files


class FakeEmbeddings(Embeddings):
    def embed_documents(self, texts):
        return [[float(len(t)), 1.0] for t in texts]

    def embed_query(self, text):
        return self.embed_documents([text])[0]


def test_stale_profile_files(tmp_path):
    (tmp_path / "profile").mkdir()
    resume = tmp_path / "resume.pdf"
    old = tmp_path / "profile" / "resume_facts.yaml"
    new = tmp_path / "profile" / "application_facts.yaml"
    for path, mtime in ((old, 100), (resume, 200), (new, 300)):
        path.write_text("x")
        os.utime(path, (mtime, mtime))

    assert stale_profile_files(tmp_path, resume) == ["profile/resume_facts.yaml"]
    assert stale_profile_files(tmp_path, tmp_path / "missing.pdf") == []


def test_faiss_rebuilds_when_answer_edited(tmp_path, monkeypatch):
    memory = tmp_path / "user_memory.json"
    config = SimpleNamespace(
        base_dir=tmp_path,
        user_memory_path=memory,
        llm=SimpleNamespace(use_faiss_memory=True, faiss_index_dir="faiss", embeddings_model="fake"),
    )
    monkeypatch.setattr(embeddings, "get_embeddings", lambda _name: FakeEmbeddings())

    def answers_after_saving(answer, mtime):
        memory.write_text(json.dumps({"question_answers": {"k": {"question": "Notice period?", "answer": answer}}}))
        os.utime(memory, (mtime, mtime))
        monkeypatch.setattr(llm_answers, "load_memory", lambda _base: json.loads(memory.read_text()))
        store = llm_answers._get_faiss_store(config)
        return [d.metadata["a"] for d in store.docstore._dict.values()]

    assert answers_after_saving("30 days", 100) == ["30 days"]
    assert answers_after_saving("15 days", 200) == ["15 days"]
