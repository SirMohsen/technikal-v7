class StudyBankRouter:
    """Keep study/practice content in its own physical database."""

    route_app_labels = {"studybank"}

    def db_for_read(self, model, **hints):
        if model._meta.app_label in self.route_app_labels:
            return "studybank"
        return None

    def db_for_write(self, model, **hints):
        if model._meta.app_label in self.route_app_labels:
            return "studybank"
        return None

    def allow_relation(self, obj1, obj2, **hints):
        labels = {obj1._meta.app_label, obj2._meta.app_label}
        if labels & self.route_app_labels:
            return obj1._state.db == obj2._state.db == "studybank"
        return None

    def allow_migrate(self, db, app_label, model_name=None, **hints):
        if app_label in self.route_app_labels:
            return db == "studybank"
        if db == "studybank":
            return False
        return None
