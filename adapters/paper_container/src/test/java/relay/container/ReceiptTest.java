package relay.container;
import java.nio.ByteBuffer;
import java.util.ArrayList;
import java.util.List;
import java.util.UUID;

public class ReceiptTest {
    public static void main(String[] args) {
        var actor=UUID.fromString("00000000-0000-0000-0000-000000000001");
        var target=UUID.fromString("00000000-0000-0000-0000-000000000002");
        for(int kind:List.of(Receipt.CHEST,Receipt.TABLE,Receipt.MERCHANT)) {
            var source=kind==Receipt.MERCHANT?Receipt.Source.merchant("minecraft:overworld",9,target)
                :Receipt.Source.block(kind,"minecraft:overworld",1,64,2);
            var slots=new ArrayList<Receipt.Item>();
            for(int i=0;i<Receipt.slots(kind);i++) slots.add(new Receipt.Item(-1,0,true));
            slots.set(0,new Receipt.Item(13,3,true));
            List<Receipt.Quote> quotes=kind==Receipt.MERCHANT?List.of(new Receipt.Quote(0,
                new Receipt.Item(11,2,true),new Receipt.Item(-1,0,true),new Receipt.Item(13,3,true),1,false)):List.of();
            byte[] encoded=Receipt.encode(1,4,actor,7,2,5,source,true,slots,quotes.size(),quotes);
            var b=ByteBuffer.wrap(encoded);
            assert b.get()==1 && b.getInt()==1 && b.getInt()==4;
            assert b.getLong()==actor.getMostSignificantBits() && b.getLong()==actor.getLeastSignificantBits();
            assert b.getInt()==7 && b.getLong()==2 && b.getInt()==5 && b.get()==kind;
            try { Receipt.encode(1,4,actor,7,2,5,source,true,List.of(),quotes.size(),quotes); assert false; }
            catch(IllegalArgumentException expected) {}
            try { Receipt.encode(1,4,actor,0,2,5,source,true,slots,quotes.size(),quotes); assert false; }
            catch(IllegalArgumentException expected) {}
            System.out.println(java.util.HexFormat.of().formatHex(encoded));
            byte[] extended=Receipt.encodeExtended(3,4,actor,7,2,6,source,
                new Receipt.Item(11,2,true),slots,quotes.size(),quotes);
            assert extended[0]==3 && extended.length==encoded.length+9;
            System.out.println("extended:"+java.util.HexFormat.of().formatHex(extended));
            if(kind==Receipt.CHEST) {
                var marker=UUID.fromString("00000000-0000-0000-0000-000000000003");
                var remembered=Receipt.placementKey(actor,target,1,64,2)+marker;
                assert Receipt.matchPlacement(remembered,actor,target,1,64,2).equals(marker);
                assert Receipt.matchPlacement(null,actor,target,1,64,2)==null;
                assert Receipt.matchPlacement(remembered,target,target,1,64,2)==null;
                assert Receipt.matchPlacement(remembered,actor,actor,1,64,2)==null;
                assert Receipt.matchPlacement(remembered,actor,target,2,64,2)==null;
                assert Receipt.matchPlacement(remembered+"x",actor,target,1,64,2)==null;
                var opened=Receipt.encodeExtended(1,4,actor,7,2,5,source,new Receipt.Item(-1,0,true),slots,0,List.of());
                var later=Receipt.placement(opened,target,marker);
                assert later[0]==4 && later.length==opened.length+32;
                System.out.println("placement:"+java.util.HexFormat.of().formatHex(later));
            } else {
                try { Receipt.placement(extended,target,actor); assert false; }
                catch(IllegalArgumentException expected) {}
            }
        }
        // Actual Java role bytes: one current input, one fuel, no forged empty-slot role.
        var furnace=Receipt.Source.block(Receipt.FURNACE,"minecraft:overworld",1,64,2);
        var slots=new ArrayList<Receipt.Item>();
        for(int i=0;i<39;i++)slots.add(new Receipt.Item(-1,0,true));
        slots.set(3,new Receipt.Item(11,2,true));
        slots.set(4,new Receipt.Item(13,3,true));
        var roles=ByteBuffer.allocate(36*9);
        for(int i=0;i<36;i++)roles.put((byte)(i==0?1:i==1?2:0)).putInt(i==0?12:-1).putInt(i==0?1:0);
        var encodedFurnace=Receipt.encodeExtended(5,4,actor,7,2,6,furnace,
            new Receipt.Item(-1,0,true),slots,0,List.of(),roles.array());
        assert encodedFurnace[0]==3 && encodedFurnace[41]==Receipt.FURNACE;
        try { Receipt.encodeExtended(5,4,actor,7,2,6,furnace,new Receipt.Item(-1,0,true),
                slots,0,List.of(),new byte[36*9]); assert false; }
        catch(IllegalArgumentException expected){}
        System.out.println("furnace:"+java.util.HexFormat.of().formatHex(encodedFurnace));
        var closure=Receipt.closed(2,4,actor,7,2);
        assert ByteBuffer.wrap(closure).get()==2 && closure.length==37;
        System.out.println(java.util.HexFormat.of().formatHex(closure));
        System.out.println("Receipt encode controls PASS");
    }
}
