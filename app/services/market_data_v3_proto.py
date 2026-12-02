"""Runtime protobuf class for Upstox Market Data Feed V3.

The descriptor mirrors Upstox's public ``MarketDataFeed.proto``. Building it
at import time avoids checking generated-code/compiler artifacts into the app.
"""

from __future__ import annotations

from google.protobuf import descriptor_pb2, descriptor_pool, message_factory

_PACKAGE = "com.upstox.marketdatafeederv3udapi.rpc.proto"
_F = descriptor_pb2.FieldDescriptorProto


def _field(
    message: descriptor_pb2.DescriptorProto,
    name: str,
    number: int,
    field_type: int,
    *,
    label: int = _F.LABEL_OPTIONAL,
    type_name: str | None = None,
    oneof_index: int | None = None,
) -> None:
    item = message.field.add(name=name, number=number, type=field_type, label=label)
    if type_name:
        item.type_name = type_name
    if oneof_index is not None:
        item.oneof_index = oneof_index


def _message(schema: descriptor_pb2.FileDescriptorProto, name: str) -> descriptor_pb2.DescriptorProto:
    return schema.message_type.add(name=name)


def _qualified(name: str) -> str:
    return f".{_PACKAGE}.{name}"


def _build_feed_response_class():
    schema = descriptor_pb2.FileDescriptorProto(
        name="MarketDataFeed.proto",
        package=_PACKAGE,
        syntax="proto3",
    )

    for enum_name, values in (
        ("Type", ("initial_feed", "live_feed", "market_info")),
        ("RequestMode", ("ltpc", "full_d5", "option_greeks", "full_d30")),
        (
            "MarketStatus",
            ("PRE_OPEN_START", "PRE_OPEN_END", "NORMAL_OPEN", "NORMAL_CLOSE", "CLOSING_START", "CLOSING_END"),
        ),
    ):
        enum = schema.enum_type.add(name=enum_name)
        for number, value in enumerate(values):
            enum.value.add(name=value, number=number)

    ltpc = _message(schema, "LTPC")
    _field(ltpc, "ltp", 1, _F.TYPE_DOUBLE)
    _field(ltpc, "ltt", 2, _F.TYPE_INT64)
    _field(ltpc, "ltq", 3, _F.TYPE_INT64)
    _field(ltpc, "cp", 4, _F.TYPE_DOUBLE)

    quote = _message(schema, "Quote")
    _field(quote, "bidQ", 1, _F.TYPE_INT64)
    _field(quote, "bidP", 2, _F.TYPE_DOUBLE)
    _field(quote, "askQ", 3, _F.TYPE_INT64)
    _field(quote, "askP", 4, _F.TYPE_DOUBLE)

    market_level = _message(schema, "MarketLevel")
    _field(
        market_level,
        "bidAskQuote",
        1,
        _F.TYPE_MESSAGE,
        label=_F.LABEL_REPEATED,
        type_name=_qualified("Quote"),
    )

    ohlc = _message(schema, "OHLC")
    for name, number, field_type in (
        ("interval", 1, _F.TYPE_STRING),
        ("open", 2, _F.TYPE_DOUBLE),
        ("high", 3, _F.TYPE_DOUBLE),
        ("low", 4, _F.TYPE_DOUBLE),
        ("close", 5, _F.TYPE_DOUBLE),
        ("vol", 6, _F.TYPE_INT64),
        ("ts", 7, _F.TYPE_INT64),
    ):
        _field(ohlc, name, number, field_type)

    market_ohlc = _message(schema, "MarketOHLC")
    _field(
        market_ohlc,
        "ohlc",
        1,
        _F.TYPE_MESSAGE,
        label=_F.LABEL_REPEATED,
        type_name=_qualified("OHLC"),
    )

    greeks = _message(schema, "OptionGreeks")
    for number, name in enumerate(("delta", "theta", "gamma", "vega", "rho"), start=1):
        _field(greeks, name, number, _F.TYPE_DOUBLE)

    market_full = _message(schema, "MarketFullFeed")
    for name, number, type_name in (
        ("ltpc", 1, "LTPC"),
        ("marketLevel", 2, "MarketLevel"),
        ("optionGreeks", 3, "OptionGreeks"),
        ("marketOHLC", 4, "MarketOHLC"),
    ):
        _field(market_full, name, number, _F.TYPE_MESSAGE, type_name=_qualified(type_name))
    for name, number, field_type in (
        ("atp", 5, _F.TYPE_DOUBLE),
        ("vtt", 6, _F.TYPE_INT64),
        ("oi", 7, _F.TYPE_DOUBLE),
        ("iv", 8, _F.TYPE_DOUBLE),
        ("tbq", 9, _F.TYPE_DOUBLE),
        ("tsq", 10, _F.TYPE_DOUBLE),
    ):
        _field(market_full, name, number, field_type)

    index_full = _message(schema, "IndexFullFeed")
    _field(index_full, "ltpc", 1, _F.TYPE_MESSAGE, type_name=_qualified("LTPC"))
    _field(index_full, "marketOHLC", 2, _F.TYPE_MESSAGE, type_name=_qualified("MarketOHLC"))

    full_feed = _message(schema, "FullFeed")
    full_feed.oneof_decl.add(name="FullFeedUnion")
    _field(full_feed, "marketFF", 1, _F.TYPE_MESSAGE, type_name=_qualified("MarketFullFeed"), oneof_index=0)
    _field(full_feed, "indexFF", 2, _F.TYPE_MESSAGE, type_name=_qualified("IndexFullFeed"), oneof_index=0)

    first = _message(schema, "FirstLevelWithGreeks")
    _field(first, "ltpc", 1, _F.TYPE_MESSAGE, type_name=_qualified("LTPC"))
    _field(first, "firstDepth", 2, _F.TYPE_MESSAGE, type_name=_qualified("Quote"))
    _field(first, "optionGreeks", 3, _F.TYPE_MESSAGE, type_name=_qualified("OptionGreeks"))
    _field(first, "vtt", 4, _F.TYPE_INT64)
    _field(first, "oi", 5, _F.TYPE_DOUBLE)
    _field(first, "iv", 6, _F.TYPE_DOUBLE)

    feed = _message(schema, "Feed")
    feed.oneof_decl.add(name="FeedUnion")
    _field(feed, "ltpc", 1, _F.TYPE_MESSAGE, type_name=_qualified("LTPC"), oneof_index=0)
    _field(feed, "fullFeed", 2, _F.TYPE_MESSAGE, type_name=_qualified("FullFeed"), oneof_index=0)
    _field(feed, "firstLevelWithGreeks", 3, _F.TYPE_MESSAGE, type_name=_qualified("FirstLevelWithGreeks"), oneof_index=0)
    _field(feed, "requestMode", 4, _F.TYPE_ENUM, type_name=_qualified("RequestMode"))

    market_info = _message(schema, "MarketInfo")
    status_entry = market_info.nested_type.add(name="SegmentStatusEntry")
    status_entry.options.map_entry = True
    _field(status_entry, "key", 1, _F.TYPE_STRING)
    _field(status_entry, "value", 2, _F.TYPE_ENUM, type_name=_qualified("MarketStatus"))
    _field(
        market_info,
        "segmentStatus",
        1,
        _F.TYPE_MESSAGE,
        label=_F.LABEL_REPEATED,
        type_name=f"{_qualified('MarketInfo')}.SegmentStatusEntry",
    )

    response = _message(schema, "FeedResponse")
    feed_entry = response.nested_type.add(name="FeedsEntry")
    feed_entry.options.map_entry = True
    _field(feed_entry, "key", 1, _F.TYPE_STRING)
    _field(feed_entry, "value", 2, _F.TYPE_MESSAGE, type_name=_qualified("Feed"))
    _field(response, "type", 1, _F.TYPE_ENUM, type_name=_qualified("Type"))
    _field(
        response,
        "feeds",
        2,
        _F.TYPE_MESSAGE,
        label=_F.LABEL_REPEATED,
        type_name=f"{_qualified('FeedResponse')}.FeedsEntry",
    )
    _field(response, "currentTs", 3, _F.TYPE_INT64)
    _field(response, "marketInfo", 4, _F.TYPE_MESSAGE, type_name=_qualified("MarketInfo"))

    pool = descriptor_pool.DescriptorPool()
    pool.Add(schema)
    return message_factory.GetMessageClass(pool.FindMessageTypeByName(f"{_PACKAGE}.FeedResponse"))


FeedResponse = _build_feed_response_class()


def decode_feed_response(payload: bytes):
    message = FeedResponse()
    message.ParseFromString(payload)
    return message
