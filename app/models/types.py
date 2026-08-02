from sqlalchemy import BigInteger, Integer

BigIntId = BigInteger().with_variant(Integer, "sqlite")

