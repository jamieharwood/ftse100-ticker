"""In-memory stand-in for the Mongo collections the app touches.

Filters the queries the paper portfolio and research routes actually send.
Existing web tests keep their own fakes so a new query method there still has
to be added deliberately.
"""
import copy


def match(doc, query):
    if not query:
        return True
    for key, expected in query.items():
        value = doc.get(key)
        if isinstance(expected, dict):
            for op, operand in expected.items():
                if op == "$in" and value not in operand:
                    return False
                if op == "$gte" and not (value is not None and value >= operand):
                    return False
                if op == "$gt" and not (value is not None and value > operand):
                    return False
                if op == "$lte" and not (value is not None and value <= operand):
                    return False
                if op == "$lt" and not (value is not None and value < operand):
                    return False
                if op == "$eq" and value != operand:
                    return False
        elif value != expected:
            return False
    return True


class MemCursor(list):
    def sort(self, field, direction=1):
        if isinstance(field, list):
            field, direction = field[0]
        return MemCursor(sorted(self, key=lambda doc: doc.get(field, ""), reverse=direction < 0))

    def limit(self, n):
        return MemCursor(self[:n])


class MemCollection:
    def __init__(self):
        self.docs = []

    def find(self, query=None, projection=None):
        del projection
        return MemCursor(copy.deepcopy(doc) for doc in self.docs if match(doc, query or {}))

    def find_one(self, query=None):
        for doc in self.docs:
            if match(doc, query or {}):
                return copy.deepcopy(doc)
        return None

    def insert_one(self, doc):
        stored = copy.deepcopy(doc)
        stored.setdefault("_id", f"id-{len(self.docs) + 1}")
        self.docs.append(stored)
        return stored

    def replace_one(self, query, doc, upsert=False):
        stored = copy.deepcopy(doc)
        for index, existing in enumerate(self.docs):
            if match(existing, query or {}):
                self.docs[index] = stored
                return
        if upsert:
            self.docs.append(stored)

    def delete_many(self, query):
        self.docs = [doc for doc in self.docs if not match(doc, query or {})]


class MemDB:
    def __init__(self):
        self.constituents = MemCollection()
        self.prices = MemCollection()
        self.paper_portfolio = MemCollection()
        self.paper_trades = MemCollection()
        self.paper_snapshots = MemCollection()
        self.paper_signals = MemCollection()
