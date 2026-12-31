package team.winefox.local;

import com.github.tartaricacid.touhoulittlemaid.entity.passive.EntityMaid;
import net.minecraft.world.InteractionHand;
import net.minecraft.world.entity.LivingEntity;
import net.minecraft.world.entity.ai.memory.MemoryModuleType;
import net.minecraft.world.item.ItemStack;
import net.neoforged.fml.ModList;

/** Use the blade's normal use/release lifecycle so its own eligibility and cost still apply. */
final class WorkArts {
    private final MaidWork desk;
    private final BladeTimeline timeline=new BladeTimeline();
    void detach(){reset();timeline.clear();}
    private boolean charging;
    private ItemStack held=ItemStack.EMPTY;
    private LivingEntity focus;
    private int nextTry;
    private String lastArt="";

    WorkArts(MaidWork desk){this.desk=desk;}
    String last(){return lastArt;}
    boolean charging(){return charging;}
    void reset(){
        abort();
        lastArt="";
        nextTry=0;
    }
    void abort(){
        if(!charging)return;
        EntityMaid m=desk.maid();
        if(m!=null && m.isUsingItem() && m.getUseItem()==held)m.stopUsingItem();
        if(!held.isEmpty())WorkEquipment.target(held,null);
        focus=null;held=ItemStack.EMPTY;charging=false;
    }

    boolean act(LivingEntity target){
        EntityMaid m=desk.maid();
        MaidJob j=desk.order();
        ItemStack stack=m.getMainHandItem();
        if(!WorkEquipment.blade(stack)||ModList.get().isLoaded("true_power_of_maid")){
            abort();
            if(j.wantsArt())desk.phase("locked");
            return j.wantsArt();
        }
        if(!charging&&m.tickCount<nextTry)return j.wantsArt();
        if(!charging && (target==null || !target.isAlive() || !m.hasLineOfSight(target)))return false;
        var b=WorkEquipment.facts(m,stack);
        if(b==null||b.locked()||b.ticks()<1||b.ticks()>200||
                (!j.art().isBlank()&&!j.art().equals(b.name()))){
            abort();if(j.wantsArt())desk.phase("locked");
            return j.wantsArt();
        }
        if(charging&&(stack!=held||focus!=target||!target.isAlive()||!m.hasLineOfSight(target))){
            abort();return j.wantsArt();
        }
        if(!charging){
            if(!j.wantsArt() && (b.souls()<b.cost() || target.distanceToSqr(m)<9 ||
                    m.level().getEntitiesOfClass(LivingEntity.class,target.getBoundingBox().inflate(3),
                    other->other!=m&&other!=target&&other.isAlive()&&!m.canAttack(other)).size()>0))return false;
            if(j.wantsArt()&&b.souls()<b.cost()&&stack.isDamageableItem()&&
                    stack.getMaxDamage()-stack.getDamageValue()<=1&&!j.permission()){
                desk.phase("approval");return true;
            }
            if(m.isUsingItem())return j.wantsArt();
            if(!WorkEquipment.target(stack,target))return j.wantsArt();
            focus=target;held=stack;
            m.startUsingItem(InteractionHand.MAIN_HAND);
            charging=m.isUsingItem();
        }
        if(!charging||!m.isUsingItem()){abort();return j.wantsArt();}
        m.getBrain().eraseMemory(MemoryModuleType.ATTACK_TARGET);
        m.getLookControl().setLookAt(target,45,45);
        m.getNavigation().stop();
        if(m.getTicksUsingItem()>=b.ticks()+1){
            var before=b.combo();
            int wear=stack.getDamageValue();
            m.releaseUsingItem();
            var after=WorkEquipment.facts(m,stack);
            nextTry=m.tickCount+80;
            boolean cast=after!=null&&!after.combo().endsWith(":none")&&!after.combo().equals(before)
                    &&(after.souls()<b.souls()||stack.getDamageValue()>wear||b.cost()==0);
            if(cast){
                lastArt=b.name();
                desk.artUsed(lastArt);
                if(timeline.follow(m,stack,target)){
                    charging=false;
                    focus=null;
                    held=ItemStack.EMPTY;
                }
                if(j.wantsArt())desk.credit(1,"art");
            }else if(j.wantsArt())desk.phase("locked");
            abort();
        }
        return true;
    }
}
