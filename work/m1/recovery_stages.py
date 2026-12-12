"""Hook-free candidates with local, inspectable JDK and exception-flow evidence."""

from collections import defaultdict

from dependence import reachable


CONNECT = {
    'java.net.Socket#connect(Ljava/net/SocketAddress;)V',
    'java.net.Socket#connect(Ljava/net/SocketAddress;I)V',
    'java.nio.channels.SocketChannel#connect(Ljava/net/SocketAddress;)Z',
    'java.net.URLConnection#connect()V',
    'java.net.HttpURLConnection#connect()V',
    'javax.net.ssl.SSLSocket#startHandshake()V',
}
READ = {
    owner + '#read' + desc
    for owner in ('java.io.InputStream', 'java.io.BufferedInputStream', 'java.io.FilterInputStream',
                  'java.io.DataInputStream')
    for desc in ('()I', '([B)I', '([BII)I')
} | {'java.nio.channels.SocketChannel#read(Ljava/nio/ByteBuffer;)I'}
IO_ERRORS = {
    'java.io.IOException', 'java.io.InterruptedIOException', 'java.io.EOFException',
    'java.net.SocketTimeoutException', 'java.net.SocketException', 'java.net.ConnectException',
    'java.net.UnknownHostException', 'java.net.NoRouteToHostException', 'java.net.ProtocolException',
    'javax.net.ssl.SSLException', 'javax.net.ssl.SSLHandshakeException',
}


def infer_stages(graph, affected, boundaries):
    candidates = defaultdict(list)
    rows = []

    def add(node, stage, mode, basis, **evidence):
        candidates[node].append(len(rows))
        rows.append(dict(stage=stage, mode=mode, method=graph.nodes[node]['method'],
                         status='HEURISTIC_CANDIDATE', match_basis=basis, evidence=evidence,
                         hook_nodes=[node], affected_anchors=[],
                         boundary_candidates=boundaries.get(stage, [])))

    for call in graph.calls:
        target = call['declared']
        if target in CONNECT or target in READ:
            stage = 'CONNECT' if target in CONNECT else 'READ_RESP'
            add(call['site'], stage, 'invoke', 'JDK_IO_SIGNATURE', target=target)

    normal = defaultdict(list)
    for u, v, kind in graph.cfg:
        if kind in ('NORMAL', 'BRANCH'):
            normal[u].append(v)
    caught_calls = defaultdict(set)
    for u, v, kind, *_ in graph.pdg:
        if kind == 'CAUGHT_VALUE' and graph.nodes[u]['kind'] == 'CALL_OUTCOME':
            caught_calls[v].add(graph.nodes[u]['call_site'])
    handlers = defaultdict(set)
    retries = defaultdict(set)
    for method, begin, end, handler, exception in graph.traps:
        if exception in IO_ERRORS:
            handlers[handler].add(exception)
            retries[handler].update(u for u in caught_calls[handler] if begin <= u < end)
    for handler, errors in sorted(handlers.items()):
        add(handler, 'RECOVER_EXCEPTION', 'handler', 'IO_CATCH', exceptions=sorted(errors))
        if retries[handler]:
            # A handler must be able to return to the same protected throwing call.
            for site in sorted(retries[handler] & reachable([handler], normal)):
                add(site, 'RETRY', 'invoke', 'IO_HANDLER_REENTRY', handler=handler,
                    exceptions=sorted(errors))
    if candidates:
        for hit in affected:
            for node in hit['backward_slice']:
                for index in candidates.get(node, ()):
                    rows[index]['affected_anchors'].append(hit['anchor'])
    return rows
