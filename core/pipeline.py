# core/pipeline.py
import pickle
from core.models import Submission, FeatureVector, SimilarityResult, Candidate
from data.collectors.codeforces.CodeforcesCollector import CodeforcesCollector
from data.repositories.result_repository import SimilarityResultRepository
from data.repositories.candidate_repository import SimilarityCandidateRepository
from parsing.encoder import ASTEncoder
from features.extractor import FeatureExtractor
from similarity.engine import SimilarityEngine
from ranking.scorer import Ranker
from core.config import CF_KEY, CF_SECRET
from logger_config import get_logger
from report.generator import ReportGenerator


class Pipeline:

    def __init__(self, threshold: float = 0.75):
        self.logger = get_logger(__name__)
        self.threshold = threshold
        self.collector = CodeforcesCollector(CF_KEY, CF_SECRET)
        self.ast_parser = ASTEncoder()
        self.feature_extractor = FeatureExtractor()
        self.engine = SimilarityEngine()
        self.result_repo = SimilarityResultRepository()
        self.rank_repo = SimilarityCandidateRepository()
        self.ranker = Ranker()
        # group_id и contest_id обновляются в run() после старта
        self.report_generator = ReportGenerator(threshold=threshold)
        self.logger.info("initialization successful")

    def run(self, contest_id: str, group_id: str, on_stage=None):
        self.logger.info("start work with 'fetch_submissions'")
        if on_stage:
            on_stage("Загрузка решений из Codeforces")
        self.collector.fetch_submissions(contest_id, group_id)

        self.logger.info("collect ast")
        if on_stage:
            on_stage("Построение синтаксических деревьев")
        dirty_features = self.ast_parser.encode()
        with open("stage_save.pkl", "wb") as f:
            pickle.dump(dirty_features, f)

        self.logger.info("feature in extraction")
        if on_stage:
            on_stage("Извлечение признаков")
        features = self.feature_extractor.extract(dirty_features)

        self.logger.info("similarity extraction")
        if on_stage:
            on_stage("Сравнение решений")
        results = self.engine.extract(features)
        self.result_repo.save_many(results)

        self.logger.info("ranking")
        if on_stage:
            on_stage("Ранжирование и сохранение результатов")
        candidates = self.ranker.rate(results)
        self.rank_repo.save_many(candidates)
        self.logger.info("ranking done")

        # Прописываем contest/group в генератор отчётов после успешного запуска
        self.report_generator.contest_id = contest_id
        self.report_generator.group_id   = group_id

        return candidates

    def run_local(self, directory: str, contest_id: int = 0):
        """Запустить pipeline на локальных файлах вместо CF API."""
        from data.collectors.local.LocalCollector import LocalCollector
        local_collector = LocalCollector()

        self.logger.info(f"start work with local directory: {directory}")
        local_collector.fetch_submissions(directory, contest_id=contest_id)

        self.logger.info("collect ast")
        dirty_features = self.ast_parser.encode()

        self.logger.info("feature in extraction")
        features = self.feature_extractor.extract(dirty_features)

        self.logger.info("similarity extraction")
        results = self.engine.extract(features)
        self.result_repo.save_many(results)

        self.logger.info("ranking")
        candidates = self.ranker.rate(results)
        self.rank_repo.save_many(candidates)
        self.logger.info("ranking done")

        self.report_generator.contest_id = str(contest_id)

        return candidates

    def get_report_text(self) -> str:
        return self.report_generator.generate_text()

    def get_report_json(self) -> str:
        return self.report_generator.generate_json()
