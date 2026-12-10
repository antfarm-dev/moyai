import pytest


@pytest.mark.asyncio
async def test_receipt_store_uses_immutable_distinct_records_and_blocks_replay():
    from moyai.kubernetes_checkpoints import CheckpointConflict
    from moyai.substrate_receipts import SubstrateReceipts
    objects = {}
    class Store:
        bucket = 'private'
        async def s3(self, method, **kwargs):
            assert method == 'put_object'
            assert kwargs['Bucket'] == 'private'
            assert kwargs['IfNoneMatch'] == '*'
            key = kwargs['Key']
            if key in objects:
                raise CheckpointConflict('exists')
            objects[key] = kwargs['Body']
    receipt = SubstrateReceipts(Store(), 'prefix')
    assert await receipt.begin('a' * 64) is True
    assert await receipt.begin('a' * 64) is False
    await receipt.confirm('a' * 64, 'uid')
    assert len(objects) == 2
    with pytest.raises(CheckpointConflict):
        await receipt.confirm('a' * 64, 'another-uid')


def test_receipt_rejects_invalid_key_prefix_and_identity():
    from moyai.substrate_receipts import SubstrateReceipts
    with pytest.raises(ValueError):
        SubstrateReceipts(object(), '../unsafe')
    r = SubstrateReceipts(object(), 'prefix')
    with pytest.raises(ValueError):
        r.key('../other', 'pending')


@pytest.mark.asyncio
async def test_confirmed_receipt_requires_matching_identity_and_uid():
    from pydantic_ai.workspaces import WorkspaceUnavailableError

    from moyai.substrate_receipts import SubstrateReceipts
    class Store:
        bucket = 'private'
        value = None
        async def s3(self, method, **kwargs):
            assert method == 'get_object'
            if self.value is None:
                raise WorkspaceUnavailableError('missing')
            return self.value
    store = Store()
    receipts = SubstrateReceipts(store, 'prefix')
    identity = 'a' * 64
    assert await receipts.confirmed(identity) is None
    store.value = {'version': 1, 'identity': identity, 'uid': 'uid'}
    assert await receipts.confirmed(identity) == 'uid'
    for invalid in ({'version': 2, 'identity': identity, 'uid': 'uid'},
                    {'version': 1, 'identity': 'b' * 64, 'uid': 'uid'},
                    {'version': 1, 'identity': identity, 'uid': ''}):
        store.value = invalid
        with pytest.raises(WorkspaceUnavailableError):
            await receipts.confirmed(identity)
