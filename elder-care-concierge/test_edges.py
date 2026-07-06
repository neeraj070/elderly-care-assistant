from google.adk.workflow import Workflow, node

@node
def f(x):
    return x

@node
def g(x):
    return x

@node
def h(x):
    return x

w = Workflow(name='test', edges=[
    ('START', f, {'PASS': g, 'FAIL': h}),
])
print('Workflow created successfully!')
print(f'Graph nodes: {[n.name for n in w.graph.nodes]}')
print(f'Graph edges: {[(e.from_node.name, e.to_node.name, e.route) for e in w.graph.edges]}')
