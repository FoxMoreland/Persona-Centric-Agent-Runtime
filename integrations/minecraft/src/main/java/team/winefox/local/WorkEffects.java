package team.winefox.local;

import com.github.tartaricacid.touhoulittlemaid.entity.passive.EntityMaid;
import com.github.tartaricacid.touhoulittlemaid.init.InitEntities;
import net.minecraft.core.BlockPos;
import net.minecraft.world.item.Items;
import net.minecraft.world.level.block.Blocks;
import net.minecraft.world.level.block.BeehiveBlock;

/** Compare the intended block and the immediate consequences of this maid's own action. */
public final class WorkEffects {
    private WorkEffects(){}
    public record Before(BlockPos pos,int bottles,int combs,int torches,boolean valid){}
    public static Before before(EntityMaid m,boolean torch){
        var w=MaidWork.current(m);
        if(w==null||!w.active())return null;
        var target=m.getBrain().getMemory(InitEntities.TARGET_POS.get()).orElse(null);
        if(target==null)return null;
        var p=target.currentBlockPosition();
        if(torch)p=p.above();
        var b=m.level().getBlockState(p);
        if(torch)return new Before(p,0,0,MaidField.count(m,Items.TORCH),!b.is(Blocks.TORCH));
        return new Before(p,MaidField.count(m,Items.HONEY_BOTTLE),MaidField.count(m,Items.HONEYCOMB),
                0,b.hasProperty(BeehiveBlock.HONEY_LEVEL)&&b.getValue(BeehiveBlock.HONEY_LEVEL)==5);
    }
    public static boolean allow(EntityMaid m,String mode){
        var w=MaidWork.current(m);
        if(w==null || !w.order().mode().equals(mode))return true;
        if(!w.active())return false;
        if(mode.equals("honey")){
            String result=w.order().result();
            var shears=m.getMainHandItem().canPerformAction(net.neoforged.neoforge.common.ItemAbilities.SHEARS_HARVEST);
            if((result.equals("bottle")&&shears)||(result.equals("comb")&&!shears))return false;
        }
        return true;
    }
    public static void after(EntityMaid m,Before previous,boolean torch){
        var w=MaidWork.current(m);
        if(w==null || previous==null || !previous.valid()||!w.active())return;
        var b=m.level().getBlockState(previous.pos());
        if(torch){
            if(w.order().mode().equals("torch")&&b.is(Blocks.TORCH)&&MaidField.count(m,Items.TORCH)<previous.torches())
                w.credit(1,"torch");
        }else if(w.order().mode().equals("honey")&&b.hasProperty(BeehiveBlock.HONEY_LEVEL)
                &&b.getValue(BeehiveBlock.HONEY_LEVEL)<5){
            int bottles=MaidField.count(m,Items.HONEY_BOTTLE)-previous.bottles();
            int combs=MaidField.count(m,Items.HONEYCOMB)-previous.combs();
            if(bottles>0&&!w.order().result().equals("comb"))w.credit(bottles,"bottle");
            else if(combs>0&&!w.order().result().equals("bottle"))w.credit(combs,"comb");
        }
    }
}
